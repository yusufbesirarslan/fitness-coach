# AI koç akış (streaming) katmanı — Sprint 4 WS2.
#
# Neden ayrı modül: ai_coach'taki bloklayıcı döngüler AYNEN durur (/ask hâlâ
# onları kullanır — kanıtlanmış yol bozulmasın). Burada aynı araç ekosistemi
# (_dispatch_coach_tool, _COACH_TOOL_LOOP_CAP, tool tanımları) akış semantiğiyle
# yeniden koşulur.
#
# Üretilen olaylar (dict) — SSE çerçeveleme route'un işi:
#   {"type": "delta", "text": "..."}    → istemciye anında yazılacak parça
#   {"type": "done",  "text": tam metin, "usage": {...}|None, "provider": "..."}
#   {"type": "error", "key": "coach.reply_failed"}  → i18n ANAHTARI; sağlayıcı
#                                        istisna metni İSTEMCİYE ASLA sızmaz
#
# Sağlayıcı seçimi ve yedek kuralı (B-kuralı: yan etki tekrarlanmaz):
#   - İlk delta İSTEMCİYE GİTTİKTEN ya da bir araç YAN ETKİ ürettikten sonra
#     sağlayıcı DEĞİŞTİRİLMEZ. Bedrock akışı daha ilk token'dan önce (ve hiç araç
#     çalışmadan) patlarsa OpenAI yedeğine şeffafça düşülür; sonrasında patlarsa
#     dostça hata olayı gönderilir.
#   - OpenAI yedeği GERÇEK akış değildir: mevcut (araç-döngülü, doğruluğu
#     kanıtlanmış) bloklayıcı loop koşar, sonucu parçalara bölünüp akıtılır.
#     İlk-token gecikmesi kazandırmaz; UX'i ve tek bir olay sözleşmesini korur.
#     Asıl akış yolu Bedrock'tır (prod'da BEDROCK_ENABLED=1).
import json
import queue
import threading

from flask import current_app

from app.config import BEDROCK_MAX_TOKENS
from app.services import prompt_builder
from app.services import (ai_input_budget, ai_model_policy, ai_provider_call,
                          ai_spend_guard, ai_usage)

# Akış yokken metni sahte-akıtırken kullanılan parça boyutu (karakter).
CHUNK_CHARS = 48

# Bedrock akışında ilk token'dan önce hata olursa OpenAI'ya düşülür.


def _usage_of(message):
    """Sağlayıcı yanıtındaki gerçek token kullanımı (varsa) — WS6 muhasebesi."""
    usage = getattr(message, "usage", None)
    if usage is None:
        return None
    prompt_tokens = getattr(usage, "input_tokens", None)
    completion_tokens = getattr(usage, "output_tokens", None)
    if prompt_tokens is None and completion_tokens is None:
        return None
    return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}


def _add_usage(total, current):
    """Accumulate usage across every provider turn in a tool loop."""
    if current is None:
        return total
    if total is None:
        return dict(current)
    return {
        "prompt_tokens": ((total.get("prompt_tokens") or 0)
                          + (current.get("prompt_tokens") or 0)),
        "completion_tokens": ((total.get("completion_tokens") or 0)
                              + (current.get("completion_tokens") or 0)),
    }


def _chunks(text):
    for i in range(0, len(text), CHUNK_CHARS):
        yield text[i:i + CHUNK_CHARS]


def _flush_buffered(buffered, parts):
    """Release held provider text to the client and to the visible accumulator."""
    for text in buffered:
        if not text:
            continue
        parts.append(text)
        yield {"type": "delta", "text": text}


def _tool_use_names(message):
    names = []
    for block in getattr(message, "content", None) or []:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None):
            names.append(block.name)
    return names


def _tool_payload(raw):
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _work_failed(parts, tools_ran, language, usage):
    """End a turn that failed after work: a meal staged in it is still waiting,
    so its question is the reply; otherwise the error frame."""
    from app.services import ai_coach, coach_confirmation

    plan_tools = ai_coach.coach_plan_tools
    question = (None if plan_tools.plan_changed_this_turn()
                else coach_confirmation.staged_meal_question(language))
    if question is None:
        yield _bedrock_work_error(parts, tools_ran)
    else:
        yield from _emit_text(question, provider="server", usage=usage)


def _bedrock_work_error(parts, tools_ran):
    """Araç koştuktan SONRA gelen akış arızasının kullanıcıya giden çerçevesi.

    Bir plan aracı kalıcı yazma yaptıysa i18n anahtarı değişir: "yanıt
    alınamadı, tekrar dene" o durumda hem YANLIŞ (mutasyon commit'li) hem de
    ZARARLIdır (yeni istek = yeni işlem kimliği = ikinci kez uygulanan aynı
    düzenleme). Bloklayıcı yoldaki `_coach_tool_fallback` ile aynı karar.
    """
    from app.services import ai_coach

    plan_saved = ai_coach.coach_plan_tools.plan_changed_this_turn()
    pending = ai_coach.coach_plan_tools.proposal_created_this_turn()
    if plan_saved:
        key = "coach.reply_failed_plan_saved"
    elif pending:
        key = "coach.reply_failed_plan_confirmation_pending"
    else:
        key = "coach.reply_failed"
    return {
        "type": "error",
        "key": key,
        "work_performed": bool(parts or tools_ran or plan_saved or pending),
        "partial_text": "".join(parts).strip(),
    }



def _stream_bedrock_turn(messages_client, call_kwargs, *, deadline, subject=None,
                         tool_round=None, reduce=None, request_id=None):
    messages = queue.SimpleQueue()
    # Triage 2026-07-19 #6: tüketici (istemci) kopunca üretici thread Bedrock
    # akışını doğal bitimine dek sürüyordu — giden kullanıcı için faturalanan
    # token üretimi + rehin model slotu. Bayrak text_stream döngüsünde görülür
    # görülmez üretici çıkar; stream context'i ve slot hemen kapanır.
    cancelled = threading.Event()

    def produce():
        from app.services import ai_coach

        try:
            # The producer thread has no request context: attribute the call to
            # the turn's owner explicitly so the per-account ceiling applies.
            # The final payload is checked and admitted HERE, on the thread
            # that sends it: same budget, same spend charge as the blocking path.
            with ai_spend_guard.subject_scope(subject), \
                    ai_usage.request_scope(request_id), \
                    ai_provider_call.admit(
                        feature="coach", provider="bedrock-stream",
                        payload=call_kwargs, deadline=deadline,
                        tool_round=tool_round, reduce=reduce) as call:
                remaining = ai_coach._remaining_coach_turn_seconds(deadline)
                if remaining <= 0:
                    messages.put({"kind": "deadline_exhausted"})
                    return
                with call.stream(
                        messages_client.stream,
                        timeout=min(ai_coach.BEDROCK_CALL_TIMEOUT_SECONDS,
                                    remaining)) as stream:
                    for text in stream.text_stream:
                        if cancelled.is_set():
                            return
                        if text:
                            messages.put({"kind": "delta", "text": text})
                    if cancelled.is_set():
                        return
                    final = stream.get_final_message()
            messages.put({"kind": "final", "message": final})
        except Exception as exc:
            messages.put({"kind": "exception", "exception": exc})

    threading.Thread(target=produce, daemon=True).start()
    try:
        while True:
            message = messages.get()
            yield message
            if message["kind"] in {
                    "final", "exception", "deadline_exhausted"}:
                return
    finally:
        cancelled.set()


def stream_coach_answer(user_id, question, context, history, language="tr"):
    """Koç yanıtını akış olarak üret. Olay üreticisi (generator).

    ai_coach'ın araç ekosistemini kullanır; sağlayıcı yedeği yalnızca HİÇBİR
    delta gönderilmemişken mümkündür."""
    from app.services import ai_coach

    ai_coach._begin_coach_turn(question, history=history, user_id=user_id, language=language)
    resolved = ai_coach._resolve_first_party_coach_turn(user_id, language)
    if resolved is not None:
        yield from _emit_text(resolved, provider="server")
        return
    deadline = ai_coach._coach_turn_deadline()

    telemetry_fallback = False
    if ai_coach.BEDROCK_ENABLED and ai_coach._anthropic is not None:
        try:
            yield from _stream_bedrock(
                user_id, question, context, history, language,
                deadline=deadline)
            return
        except ai_coach._BedrockFallback as fallback:
            telemetry_fallback = True
            # Buraya YALNIZCA hiç delta gitmemişken ve hiç araç çalışmamışken
            # gelinir (_stream_bedrock garantisi) → sağlayıcı değişimi güvenli.
            #
            # NEDENİ de kaydet. Bu satır sebebi ATIYORDU ve üretimde her koç
            # turu buradan geçiyordu: IAM kimliğinde `bedrock:InvokeModel`
            # olmadığı için %100 403. "Yedeğe düşülüyor" tek başına bunu tek bir
            # geçici hatadan ayırt edilemez kılıyordu.
            ai_coach.log_provider_fallback(
                current_app.logger,
                "[COACH][stream] Bedrock failed before work; "
                "trying OpenAI fallback",
                fallback)

    with ai_usage.fallback_scope(telemetry_fallback, feature="coach"):
        yield from _stream_openai_fallback(
            user_id, question, context, history, language,
            deadline=deadline)


def _stream_bedrock(user_id, question, context, history, language,
                    deadline=None):
    """Bedrock (Anthropic Messages) akışlı araç-kullanım döngüsü.

    Metin önce tamponlanır. Mutasyon/kayıt araçları varsa öndeki düzyazı
    yayımlanmaz — "I've added" persistence'tan önce gidemez. Salt-okunur
    araçlarda ("Öğünlerine bakıyorum...") ve araçsız yanıtlarda tampon
    sonuç belli olunca akıtılır. Yayınlanan metin parçaları birleşip
    kalıcılaşan yanıtı oluşturur."""
    from app.services import ai_coach, coach_confirmation
    from app.services.coach_memory_provenance import DisplayOnlyReply

    if deadline is None:
        deadline = ai_coach._coach_turn_deadline()
    system = ai_coach._build_bedrock_system(context, language, user_id=user_id)
    tools = ai_coach._anthropic_tools_for_call(user_id)
    convo = prompt_builder.build_anthropic_messages(history, question)
    max_tokens = ai_coach.coach_output_tokens(BEDROCK_MAX_TOKENS)
    history_len = max(0, len(convo) - 1)
    request_id = ai_usage.current_request_id()

    parts = []
    tools_ran = 0
    usage = None

    for tool_round in range(1, ai_coach._COACH_TOOL_LOOP_CAP + 1):
        remaining = ai_coach._remaining_coach_turn_seconds(deadline)
        if remaining <= 0:
            current_app.logger.warning(
                "[COACH][stream] Bedrock turn budget exhausted")
            yield from _emit_text(ai_coach._coach_tool_fallback(language),
                                  provider="bedrock", usage=usage)
            return
        call_kwargs = {
            "model": ai_model_policy.heavy_model(),
            "max_tokens": max_tokens,
            "system": system,
            "messages": convo,
            "tools": tools,
        }
        buffered = []
        final = None
        try:
            for message in _stream_bedrock_turn(
                    ai_coach.bedrock_client.messages, call_kwargs,
                    deadline=deadline, subject=user_id, tool_round=tool_round,
                    reduce=ai_input_budget.history_reducer(0, history_len),
                    request_id=request_id):
                if message["kind"] == "delta":
                    text = message["text"]
                    if text:
                        buffered.append(text)
                elif message["kind"] == "final":
                    final = message["message"]
                elif message["kind"] == "deadline_exhausted":
                    current_app.logger.warning(
                        "[COACH][stream] Bedrock turn budget exhausted after model gate")
                    yield from _emit_text(
                        ai_coach._coach_tool_fallback(language),
                        provider="bedrock", usage=usage)
                    return
                else:
                    raise message["exception"]
        except Exception as e:
            if isinstance(e, ai_spend_guard.AISpendLimitExceeded):
                # Spend ceiling: never fall back to OpenAI and never start
                # another round; the existing localized error frame applies.
                current_app.logger.warning(
                    "[COACH][stream] spend guard refused provider call")
                yield from _work_failed(parts, tools_ran, language, usage)
                return
            if ai_coach._remaining_coach_turn_seconds(deadline) <= 0:
                current_app.logger.warning(
                    "[COACH][stream] Bedrock turn budget exhausted during provider call")
                yield from _emit_text(
                    ai_coach._coach_tool_fallback(language),
                    provider="bedrock", usage=usage)
                return
            # Yedek YALNIZCA hiçbir şey yayınlanmamış VE hiçbir araç yan etki
            # üretmemişken güvenlidir. Yayımlanmamış tampon metin istemciye
            # gitmiş sayılmaz — aksi halde sağlayıcı değiştirmek görülen
            # metni bozar / yan etkiyi tekrarlar.
            if not parts and tools_ran == 0:
                raise ai_coach._BedrockFallback(
                    f"{type(e).__name__}: {e}", cause=e)
            current_app.logger.warning(
                "[COACH][stream] Bedrock stream failed after work")
            yield from _work_failed(parts, tools_ran, language, usage)
            return

        try:
            usage = _add_usage(usage, _usage_of(final))

            if getattr(final, "stop_reason", None) == "refusal":
                # A decline is an answer: never a fallback to another model.
                current_app.logger.warning("[COACH][stream] model refusal")
                yield from _work_failed(parts, tools_ran, language, usage)
                return
            if getattr(final, "stop_reason", None) in ai_coach.MAX_TOKENS_STOPS:
                # Output ceiling (F-RB-01): the buffered round is settled like
                # the blocking path — shortened with a truthful marker or the
                # existing error frame. Never a fallback model, never a
                # continuation, and a cut tool_use block is never dispatched.
                bounded = ai_coach.bounded_coach_reply(
                    user_id, language, "".join(buffered),
                    tool_call_cut=bool(_tool_use_names(final)),
                    tool_round=tool_round)
                if bounded is None:
                    yield from _work_failed(parts, tools_ran, language, usage)
                    return
                if not parts or isinstance(bounded, DisplayOnlyReply):
                    yield from _emit_text(bounded, provider="bedrock", usage=usage)
                    return
                # Earlier rounds already streamed text: append, so the
                # persisted reply is everything the user saw.
                yield from _flush_buffered(_chunks(bounded), parts)
                yield {"type": "done", "text": "".join(parts), "usage": usage,
                       "provider": "bedrock"}
                return
            if getattr(final, "stop_reason", None) != "tool_use":
                provider_text = "".join(buffered)
                grounded = coach_confirmation.grounded_provider_reply(
                    user_id, language, provider_text)
                if (grounded != provider_text
                        or isinstance(grounded, DisplayOnlyReply)):
                    yield from _emit_text(
                        grounded, provider="server", usage=usage)
                    return
                yield from _flush_buffered(buffered, parts)
                text = "".join(parts)
                if not text and tools_ran == 0:
                    # Hiç metin yok ve hiç araç çalışmadı → soru cevaplanabilirdi,
                    # OpenAI'ya düş (bloklayıcı yoldaki B4 mantığının aynısı).
                    raise ai_coach._BedrockFallback("boş Bedrock akışı (metin yok)")
                yield {"type": "done", "text": text, "usage": usage,
                       "provider": "bedrock"}
                return

            if not coach_confirmation.holds_stream_preamble(
                    _tool_use_names(final)):
                provider_text = "".join(buffered)
                grounded = coach_confirmation.grounded_provider_reply(
                    user_id, language, provider_text)
                if grounded != provider_text:
                    buffered.clear()
                yield from _flush_buffered(buffered, parts)

            convo.append({"role": "assistant", "content": final.content})
            tool_results = []
            payloads = []
            for block in final.content:
                if getattr(block, "type", None) == "tool_use":
                    out = ai_coach._dispatch_coach_tool(
                        user_id, block.name, json.dumps(block.input or {}))
                    tools_ran += 1
                    tool_results.append({"type": "tool_result",
                                         "tool_use_id": block.id, "content": ai_coach.coach_privacy.tool_result(block.name, out, user_id=user_id)})
                    parsed = _tool_payload(out)
                    if parsed is not None:
                        payloads.append(parsed)
            convo.append({"role": "user", "content": tool_results})
            owned = coach_confirmation.reply_after_tools(
                user_id, language, payloads)
            if owned:
                yield from _emit_text(
                    owned, provider="bedrock", usage=usage)
                return
        except Exception as e:
            if not parts and tools_ran == 0:
                raise ai_coach._BedrockFallback(
                    f"{type(e).__name__}: {e}", cause=e)
            current_app.logger.warning(
                "[COACH][stream] Bedrock response processing failed after work")
            yield from _work_failed(parts, tools_ran, language, usage)
            return

    # Araç döngüsü tavana dayandı — dostça yedek metni akıt (yanıtsız bırakma).
    yield from _emit_text(ai_coach._coach_tool_fallback(language),
                          provider="bedrock", usage=usage)


def _stream_openai_fallback(user_id, question, context, history, language,
                            deadline=None):
    """OpenAI yedeği: kanıtlanmış BLOKLAYICI araç döngüsünü koşar, sonucu akıtır.

    Gerçek token akışı değildir (ilk-token kazancı yok) — amaç tek olay
    sözleşmesini ve UX'i korumak. Araç çağrılarının streaming'de birikimli
    ayrıştırılması ayrı bir doğruluk riski; yedek yolda bu riski almıyoruz."""
    from app.services import ai_coach

    if deadline is None:
        deadline = ai_coach._coach_turn_deadline()
    if ai_coach._remaining_coach_turn_seconds(deadline) <= 0:
        current_app.logger.warning(
            "[COACH][stream] turn budget exhausted before OpenAI fallback")
        yield from _emit_text(ai_coach._coach_tool_fallback(language),
                              provider="openai", usage=None)
        return

    try:
        text = ai_coach._run_coach_conversation_light(
            user_id, question, context, history, language,
            deadline=deadline)
    except Exception:
        current_app.logger.warning("[COACH][stream] OpenAI fallback failed before work")
        # "before work" normalde doğrudur (B-kuralı buraya ancak hiç araç
        # koşmadan gelinmesine izin verir), ama OpenAI döngüsünün İÇİNDE bir
        # plan aracı koşup sonrasında beklenmedik bir istisna kaçarsa mutasyon
        # commit'lidir — o durumda kullanıcıya kaydedildiğini söyle.
        yield _bedrock_work_error([], 0)
        return

    yield from _emit_text(text or "", provider=ai_model_policy.light_route()[0],
                          usage=None)


def _emit_text(text, provider, usage=None):
    from app.services.coach_memory_provenance import DisplayOnlyReply
    eligibility = ({"assistant_memory_eligible": False}
                   if isinstance(text, DisplayOnlyReply) else {})
    for chunk in _chunks(text):
        yield {"type": "delta", "text": chunk,
               **eligibility}
    yield {"type": "done", "text": text, "usage": usage, "provider": provider,
           **eligibility}
