# AI yanıt hattı orkestratörü (Sprint 4 WS3 + WS1 + WS2).
#
#   Kullanıcı Mesajı
#     → moderation.validate_question   (girdi kapısı — model-dışı, deterministik)
#     → memory_manager                 (WS1: aktif konuşma + lazy özetleme +
#                                       rolling context window; arızada client
#                                       history fallback — sohbet asla kırılmaz)
#     → context_builder.fetch_coach_context
#     → sağlayıcı:
#         generate_answer  → ai_coach._run_coach_conversation   (bloklayıcı)
#         stream_answer    → ai_stream.stream_coach_answer       (WS2, akış)
#     → response_formatter.finalize_reply  (hata-yedeği kararı + dostça metin)
#     → moderation.moderate_reply          (çıktı denetimi genişleme noktası)
#     → memory_manager.record_turn         (yalnızca GERÇEK yanıtlar — B16:
#                                           hata-yedeği hafızaya yazılmaz)
#
# /ask ve /ask/stream route'ları bu iki fonksiyonu çağırır; kota rezervasyon/
# iade kararı route'ta kalır (is_error_fallback bayrağıyla).
from flask import current_app

from app.services import ai_consent, context_builder, memory_manager, moderation, response_formatter
from app.services.coach_memory_provenance import DisplayOnlyReply


def _public_reply_fallback(language):
    """Truthful copy for an unsafe reply: a saved or waiting plan change and a
    waiting meal keep their own text, anything else is the error fallback."""
    from app.services import ai_coach
    return ai_coach._coach_tool_fallback(language, "error")


def _maybe_enqueue_summarize(conversation):
    """WS8: özetlemeyi arka-plan işine ver — worker/kuyruk varsa kuyruğa (async,
    istek yolunu bloklamaz) ve None döner. Kuyruk YOKSA satır-içi ÇALIŞTIRMAZ:
    bloklayıcı LLM özet çağrısı koç turunun önüne geçip /ask gecikmesini ikiye
    katlıyordu (triage 2026-07-19 #4). Bunun yerine yanıt üretildikten SONRA
    koşulacak ertelenmiş bir callable döner (bloklayıcıda response.call_on_close,
    akışta done aşaması). Kendi hatalarını yutar: özetleme tetiklenemezse bağlam
    penceresi yine kurulur."""
    try:
        from app.services.ai_allowances import execution as meter
        if meter.enabled():
            # A queued/deferred task would lose the action and its terminal
            # hold. Meter summary under this turn's original D1 + budget.
            memory_manager.maybe_summarize(conversation)
            return None
        from app.jobs import enqueue_or_run, get_queue
        from app.jobs.tasks import summarize_conversation
        if get_queue() is not None:
            enqueue_or_run(summarize_conversation, conversation.id)
            return None
        return _deferred_summarize(conversation.id)
    except Exception:
        current_app.logger.warning("[PIPELINE] özetleme tetiklenemedi", exc_info=True)
        return None


def _deferred_summarize(conversation_id):
    """Worker'sız kurulumda yanıt-sonrası satır-içi özetleme callable'ı üretir.

    Çağrı anında (yanıt kapanışı) app/request context kalmamış olabilir — app'i
    ŞİMDİ yakala, koşarken kendi context'ini kur. Hata asla yükselmez: arka-plan
    işi asıl akışı da yanıt kapanışını da bozamaz."""
    app = current_app._get_current_object()

    from app.services import ai_usage

    @ai_usage.bind_request
    def run():
        with app.app_context():
            try:
                from app.jobs.tasks import summarize_conversation
                summarize_conversation(conversation_id)
            except Exception:
                app.logger.warning("[PIPELINE] ertelenmiş özetleme başarısız",
                                   exc_info=True)
    return run


def _selected_conversation(user_id):
    """The conversation the request selected (Coach conversations Phase 1).

    ``None`` when no selection is in scope (legacy callers). Fenced like
    ``get_or_create_active_conversation``. A conversation deleted since the
    selection is ``False``: the reply is then returned but never persisted
    anywhere (no misdirected write).
    """
    from app.services import coach_conversation_scope
    binding = coach_conversation_scope.current()
    if binding is None or binding.owner != user_id:
        return None
    from app.extensions import db
    from app.models import CoachConversation
    ai_consent.fence_active(user_id)
    conversation = (CoachConversation.query
                    .filter_by(id=binding.conversation_id, user_id=user_id).first())
    db.session.commit()  # release the fence's owner lock
    return conversation if conversation is not None else False


def _conversation_context(conversation):
    """AI_COACH_CONVERSATION_CONTEXT window; any fault replays nothing."""
    if conversation is None:
        return []
    from app.services import coach_conversation_context
    if not coach_conversation_context.enabled():
        return []
    try:
        with _turn_binding(conversation.user_id, conversation):
            return coach_conversation_context.build_window(conversation)
    except ai_consent.ConsentDenied:
        raise
    except Exception:
        from app.extensions import db
        db.session.rollback()
        current_app.logger.warning("[PIPELINE] conversation context unavailable")
        return []


def _open_conversation(user_id):
    selected = _selected_conversation(user_id)
    if selected is None:
        return memory_manager.get_or_create_active_conversation(user_id)
    return selected or None


def _memory_stage(user_id):
    """WS1 kalıcı hafıza: aktif konuşma + bağlam penceresi (+ ertelenmiş özetleme).

    Dönüş: (conversation, prepared_history, deferred_summarize). Üçüncü öğe
    yalnızca kuyruk yokken bir callable'dır — çağıran, yanıt üretildikten sonra
    koşturur (triage 2026-07-19 #4). Arızaya dayanıklı: hafıza katmanı çökerse
    (None, None, None) ile eski client-history davranışına düşülür."""
    from app.services.ai_consent import memory_available
    if not current_app.config.get("AI_MEMORY_ENABLED", False) or not memory_available(user_id):
        # Displayable history remains separate from optional AI personalization.
        # Conversation context (Phase 1) is NOT optional memory: the turn's own
        # conversation only, under the turn's own Coach authority.
        try:
            conversation = _open_conversation(user_id)
            return conversation, _conversation_context(conversation), None
        except ai_consent.ConsentDenied:
            from app.extensions import db
            db.session.rollback()
            raise
        except Exception:
            from app.extensions import db
            db.session.rollback()
            return None, [], None
    try:
        conversation = _open_conversation(user_id)
        if conversation is None:
            return None, [], None
        deferred_summarize = _maybe_enqueue_summarize(conversation)
        return (conversation, memory_manager.build_context_window(conversation),
                deferred_summarize)
    except ai_consent.ConsentDenied:
        from app.extensions import db
        db.session.rollback()
        raise
    except Exception:
        # Commit yarıda kaldıysa session kirli kalır; rollback etmezsek sonraki
        # bağlam sorguları da patlar (hafıza arızası TÜM yanıtı düşürürdü).
        from app.extensions import db
        db.session.rollback()
        current_app.logger.warning("[PIPELINE] kalıcı hafıza kurulamadı — "
                                   "client history'ye düşülüyor", exc_info=True)
        return None, None, None


def _context_stage(user_id, question, language, handoff=None):
    """Bağlam sorgularında geçici DB arızası olsa bile function-calling akışı
    (FatSecret + SQLAlchemy) bağımsız olarak çalışmaya devam eder."""
    try:
        if handoff is None:
            return context_builder.fetch_coach_context(user_id, question,
                                                       language=language)
        return context_builder.fetch_coach_context(user_id, question,
                                                   language=language, handoff=handoff)
    except ai_consent.ConsentDenied:
        raise
    except Exception:
        current_app.logger.warning("[PIPELINE] koç bağlamı kurulamadı", exc_info=True)
        return ""


def _emit_metrics(mode, is_error=False, usage=None):
    """WS6: bir AI turunun sonunda CloudWatch metriklerini yolla (kapalıysa no-op).
    Metrik yazımı asla akışı bozmaz — ai_metrics tüm hataları yutar."""
    try:
        from app.services import ai_metrics
        ai_metrics.increment("AIErrors" if is_error else "AITurn",
                             dimensions={"mode": mode})
        if usage:
            ai_metrics.record_tokens(usage.get("prompt_tokens"),
                                     usage.get("completion_tokens"),
                                     dimensions={"mode": mode})
    except Exception:
        pass  # gözlemlenebilirlik asla asıl yolu düşürmez


def _record(conversation, question, answer, usage=None, interrupted=False,
            *, assistant_memory_eligible=False, display_kind=None, proposal_public_id=None):
    """Turu kalıcılaştır — hata sohbeti/akışı BOZMAZ (yalnızca loglanır).
    Yazılan (user, assistant) satırlarını, yazılamadıysa None döndürür."""
    if conversation is None:
        return None
    try:
        extra = {"display_kind": display_kind} if display_kind is not None else {}
        if proposal_public_id is not None:
            extra["proposal_public_id"] = proposal_public_id
        return memory_manager.record_turn(conversation, question, answer,
                                          usage=usage, interrupted=interrupted,
                                          assistant_memory_eligible=assistant_memory_eligible,
                                          **extra)
    except ai_consent.CoachConversationDeleted:
        return None
    except ai_consent.ConsentDenied:
        # A fence refusal is a decision, not a persistence fault: never
        # swallowed, so the reply is not published (LP21).
        from app.extensions import db
        db.session.rollback()
        raise
    except Exception as error:
        from app.extensions import db
        db.session.rollback()
        current_app.logger.warning("[PIPELINE] event=turn_not_stored error_type=%s",
                                   type(error).__name__)
        return None


def coach_command(question, client_history, language, handoff, conversation=None):
    """The ONE canonical Coach logical command (allowance fingerprint input).

    Shared by both Coach entry points and by the native route's
    pre-reservation terminal receipt (#547 F-FSRQ-01), so a receipt and an
    admission of the same request always carry the same fingerprint.
    ``conversation`` (Coach conversations Phase 1) is added ONLY when the
    request named one, so every legacy command is byte-identical and the same
    key reused in another conversation is a conflict, never a replay.
    """
    command = {"question": question, "history": client_history, "language": language,
               "handoff": handoff}
    if conversation is not None:
        command["conversation"] = conversation
    return command


def generate_answer(user_id, question, client_history=None, language="tr", handoff=None,
                    conversation=None):
    from app.services.ai_allowances import execution as meter
    if not meter.enabled():
        return _generate_answer(user_id, question, client_history, language, handoff)
    err_key = moderation.validate_question(question)
    if err_key:
        raise ValueError(err_key)
    command = coach_command(question, client_history, language, handoff, conversation)
    with meter.logical_action(user_id, "coach", command) as action:
        try:
            result = _generate_answer(user_id, question, client_history, language, handoff)
            if not result["is_error_fallback"]:
                action.success()
            return result
        finally:
            from app.services import coach_plan_tools
            if coach_plan_tools.plan_changed_this_turn() or coach_plan_tools.proposal_created_this_turn():
                action.success()


def _generate_answer(user_id, question, client_history=None, language="tr", handoff=None):
    """Koç sorusu için uçtan uca modüler hat (bloklayıcı — /ask).

    Dönüş: {"answer": str, "is_error_fallback": bool, "conversation_id": int|None,
    "deferred_summarize": callable|None, "recorded_turn": tuple|None}.
    `deferred_summarize`, worker'sız kurulumda yanıt istemciye gönderildikten
    SONRA koşulacak özetlemedir — route bunu response.call_on_close'a bağlar
    (triage 2026-07-19 #4). `recorded_turn`, bu turun kalıcılaşan (user,
    assistant) CoachMessage satırlarıdır; hata-yedeği, hafıza kapalı/arızalı ya
    da yazım hatasında None (LP-09 mobil taşıması okur). Geçersiz girdi için
    ValueError(i18n-anahtarı) fırlatır — HTTP durum/çeviri kararı route'undur."""
    err_key = moderation.validate_question(question)
    if err_key:
        raise ValueError(err_key)

    conversation, prepared_history, deferred_summarize = _memory_stage(user_id)
    with _turn_binding(user_id, conversation):
        return _generate_in_conversation(
            user_id, question, client_history, language, handoff,
            conversation, prepared_history, deferred_summarize)


def _turn_binding(user_id, conversation):
    """Keep the turn's conversation in scope for every pending-state writer.

    The native route already entered one; a legacy caller (web) gets the
    conversation the memory stage resolved.
    """
    from contextlib import nullcontext
    from app.services import coach_conversation_scope as scope
    from app.services import coach_conversation_context
    managed = scope.enforced()
    if (scope.current() is not None or conversation is None
            or not (managed or coach_conversation_context.enabled())):
        return nullcontext()
    operation = ai_consent.current_operation()
    generation = operation.generation if (
        operation is not None and operation.owner == user_id) else None
    return scope.scope(scope.ConversationBinding(user_id, conversation.id, generation, managed=managed))


def _generate_in_conversation(user_id, question, client_history, language, handoff,
                              conversation, prepared_history, deferred_summarize):
    conversation_id = conversation.id if conversation is not None else None
    context = (_context_stage(user_id, question, language) if handoff is None
               else _context_stage(user_id, question, language, handoff))

    # Çağrı-anı çözümleme (modül attribute'u üzerinden): testler ve gelecekteki
    # sağlayıcı değişimleri ai_coach._run_coach_conversation'ı patch'leyebilsin.
    from app.services import ai_coach
    from app.services.coach_memory_provenance import bound_proposal as _bound_proposal
    from app.services.coach_memory_provenance import display_kind as _display_kind
    try:
        answer = ai_coach._run_coach_conversation(
            user_id, question, context, client_history,
            language=language, prepared_history=prepared_history)

        assistant_memory_eligible = not isinstance(answer, DisplayOnlyReply)
        marker_kind = _display_kind(answer)
        proposal_public_id = _bound_proposal(answer)  # before any text transform
        if marker_kind is None and current_app.config.get("AI_COACH_CONVERSATION_CONTEXT", False):
            from app.services.coach_plan_tools.nutrition import clarification_context_kind
            marker_kind = clarification_context_kind()
            assistant_memory_eligible = marker_kind is None
        answer, is_fallback = response_formatter.finalize_reply(answer, language)
        if (current_app.config.get("AI_ADAPTIVE_PLAN_CONTEXT", False)
                and moderation.leaks_internal_coach_term(answer)):
            answer = _public_reply_fallback(language)
            marker_kind = _display_kind(answer)  # a waiting meal's question
            is_fallback = marker_kind is None
            assistant_memory_eligible = False
        answer = moderation.moderate_reply(answer)
    except Exception:
        _emit_metrics("blocking", is_error=True)
        raise

    # B16 disiplini hafızada da geçerli: hata-yedeği turları kalıcılaşmaz
    # (sonraki pencereye girip modeli kirletmesin, kota iadesiyle tutarlı).
    recorded_turn = None
    if not is_fallback:
        recorded_turn = _record(conversation, question, answer,
                                assistant_memory_eligible=assistant_memory_eligible,
                                display_kind=marker_kind,
                                proposal_public_id=proposal_public_id)
        if recorded_turn is None:
            # Not persisted (memory off/unavailable): the publication decision
            # itself is fenced for an operation's reply (LP21).
            ai_consent.authorize_active()
    _emit_metrics("blocking", is_error=is_fallback)

    return {"answer": answer,
            "is_error_fallback": is_fallback,
            "conversation_id": conversation_id,
            "deferred_summarize": deferred_summarize,
            "recorded_turn": recorded_turn}


def stream_answer(user_id, question, client_history=None, language="tr", handoff=None):
    from app.services.ai_allowances import execution as meter
    if not meter.enabled():
        yield from _stream_answer(user_id, question, client_history, language, handoff)
        return
    err_key = moderation.validate_question(question)
    if err_key:
        raise ValueError(err_key)
    command = coach_command(question, client_history, language, handoff)
    with meter.logical_action(user_id, "coach", command) as action:
        try:
            for event in _stream_answer(user_id, question, client_history, language, handoff):
                if event["type"] == "delta" and event.get("text"):
                    action.success()  # partial delivery consumes, including close
                elif event["type"] == "done" and not event.get("is_error_fallback"):
                    action.success()
                yield event
        finally:
            from app.services import coach_plan_tools
            if coach_plan_tools.plan_changed_this_turn() or coach_plan_tools.proposal_created_this_turn():
                action.success()


def _stream_answer(user_id, question, client_history=None, language="tr", handoff=None):
    """Koç sorusu için AKIŞLI hat (WS2 — /ask/stream). Olay üreticisi.

    Ürettiği olaylar (route bunları SSE çerçevesine sarar):
      {"type": "meta",  "conversation_id": int|None}
      {"type": "delta", "text": "..."}
      {"type": "done",  "text": str, "is_error_fallback": bool, "usage": ...}
      {"type": "error", "key": "<i18n>"}   → sağlayıcı istisnası ASLA sızmaz

    İSTEMCİ KOPARSA (GeneratorExit): o ana dek akan kısmi yanıt `interrupted=True`
    ile kalıcılaştırılır — kullanıcı ekranında gördüğü metin hafızada da durur,
    bir sonraki tur onu bağlam olarak görür. Kısmi yanıt yoksa hiçbir şey yazılmaz.

    Geçersiz girdi için ValueError(i18n-anahtarı) fırlatır (route 400'e çevirir).
    """
    err_key = moderation.validate_question(question)
    if err_key:
        raise ValueError(err_key)

    conversation, prepared_history, deferred_summarize = _memory_stage(user_id)
    context = (_context_stage(user_id, question, language) if handoff is None
               else _context_stage(user_id, question, language, handoff))

    # Kalıcı hafıza penceresi varsa onu kullan; yoksa (hafıza kapalı/arızalı)
    # bloklayıcı yoldaki client-history davranışının aynısına düş.
    if prepared_history is not None:
        history = list(prepared_history)
    else:
        history = memory_manager.sanitize_client_history(client_history)
        while history and history[-1]["role"] == "user":
            history.pop()  # widget soruyu geçmişin sonuna da iter — çift eklemeyi önle

    yield {"type": "meta",
           "conversation_id": conversation.id if conversation is not None else None}

    from app.services import ai_stream
    parts = []
    assistant_memory_eligible = True
    hold_for_public_check = bool(current_app.config.get("AI_ADAPTIVE_PLAN_CONTEXT", False))
    finished = False
    terminal_done_yielded = False
    try:
        for event in ai_stream.stream_coach_answer(
                user_id, question, context, history, language=language):
            kind = event.get("type")
            if (event.get("assistant_memory_eligible") is False
                    or isinstance(event.get("text"), DisplayOnlyReply)):
                assistant_memory_eligible = False
            if kind == "delta":
                parts.append(event.get("text") or "")
                if not hold_for_public_check:
                    yield event
            elif kind == "error":
                finished = True
                partial_text = event.get("partial_text")
                if partial_text is None:
                    partial_text = "".join(parts)
                partial_text = partial_text.strip()
                if hold_for_public_check:
                    partial_text = ""  # no unchecked partial text is public
                work_performed = bool(event.get("work_performed") or parts)
                if partial_text:
                    _record(conversation, question, partial_text,
                            interrupted=True,
                            assistant_memory_eligible=assistant_memory_eligible)
                _emit_metrics("stream", is_error=True)
                yield {"type": "error", "key": event["key"],
                       "work_performed": work_performed,
                       "partial_text": partial_text}
                return
            elif kind == "done":
                finished = True
                answer, is_fallback = response_formatter.finalize_reply(
                    event.get("text"), language)
                if hold_for_public_check:
                    if moderation.leaks_internal_coach_term(answer):
                        answer = _public_reply_fallback(language)
                        is_fallback = not isinstance(answer, DisplayOnlyReply)
                        assistant_memory_eligible = False
                    # Adaptive turns are held until validation. Tool calls and
                    # provider calls are unchanged; only visible deltas wait.
                answer = moderation.moderate_reply(answer)
                if hold_for_public_check:
                    yield {"type": "delta", "text": answer}
                if not is_fallback:
                    _record(conversation, question, answer,
                            usage=event.get("usage"),
                            assistant_memory_eligible=assistant_memory_eligible)
                _emit_metrics("stream", is_error=is_fallback,
                              usage=event.get("usage"))
                terminal_done_yielded = True
                yield {"type": "done", "text": answer,
                       "is_error_fallback": is_fallback,
                       "usage": event.get("usage")}
                return
    except GeneratorExit:
        # İstemci bağlantıyı kopardı (sekme kapandı / Durdur'a basıldı). Buradan
        # SONRA yield ETMEK YASAK — yalnızca kısmi yanıtı kalıcılaştır ve çık.
        if not finished:
            partial = "".join(parts).strip()
            if partial and not hold_for_public_check:
                _record(conversation, question, partial, interrupted=True,
                        assistant_memory_eligible=assistant_memory_eligible)
                current_app.logger.info(
                    "[PIPELINE][stream] istemci koptu — kısmi yanıt kaydedildi (%s kr)",
                    len(partial))
        raise
    finally:
        # Deliver the terminal frame before worker-less summary work begins.
        # Generator.close() still executes this block when a route stops at done.
        if terminal_done_yielded and deferred_summarize is not None:
            deferred_summarize()
