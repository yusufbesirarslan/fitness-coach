from app.services.ai_allowances.execution import exempt_operation as _allowance_exempt
# AI yanıt hattı — Hafıza Yöneticisi aşaması (Sprint 4 WS3 + WS1).
# İki hafıza katmanı:
#  1) Kalıcı DB hafızası (CoachConversation/CoachMessage): rolling context
#     window + otomatik özetleme + reset. Tarayıcı yenilense de sürer; kullanıcı
#     başına izole (tüm sorgular user_id'ye scope'lu).
#  2) Eski kısa-dönem yol (sanitize_client_history): widget'ın gönderdiği geçmiş —
#     AI_MEMORY_ENABLED=0 veya DB arızasında fallback olarak yaşamaya devam eder.
# Uzun-süreli YAPISAL hafıza (sakatlık/hedef/kısıt) ayrı bir kanaldır:
# User.user_metadata + manage_user_memory aracı (ai_coach).

COACH_HISTORY_LIMIT = 6          # son 3 alışveriş (user+assistant) yeterli bağlam


COACH_HISTORY_CHAR_CAP = 400     # her turu kırp ki istem şişmesin


# Kaba karakter→token oranı. Türkçe/İngilizce karışık metinde ~4 karakter ≈ 1
# token; kesin sayım İSTEMEZ — bütçe kararları güvenli tarafta kalsın diye
# kullanılır, gerçek kullanım sağlayıcı yanıtındaki `usage` alanından okunur.
CHARS_PER_TOKEN = 4


def estimate_tokens(text):
    """Metin için kaba token tahmini (len // 4). None güvenli."""
    return len(text or "") // CHARS_PER_TOKEN


def sanitize_client_history(raw):
    """Keep the transport signature; unproven client history is display-only.

    Only the server's provenance-checked database window can enter an AI turn.
    """
    # Client/cookie history has no server provenance and can replay legacy
    # automatic social enrichment. Display history is served separately.
    return []


# ── Kalıcı konuşma hafızası (WS1) ────────────────────────────────────────────

# Pencere kurulumunda DB'den çekilecek azami satır (bütçe zaten sınırlar; bu,
# patolojik uzun kuyruklarda sorguyu kapatan güvenlik tavanıdır).
HISTORY_FETCH_LIMIT = 100

# Özetleme daima en yeni N mesajı DIŞARIDA bırakır — taze bağlam ham kalsın,
# model az önce söyleneni özetten değil mesajdan görsün.
SUMMARY_KEEP_RECENT = 6

# Tek özetleme çağrısına giren döküm tavanı (~6k token). Kuyruk bundan uzunsa
# yalnızca sığan EN ESKİ mesajlar katlanır; summarized_upto_id son KATLANAN
# mesaja ilerler, kalanlar sonraki tura kalır (bilgi kaybı yok).
SUMMARY_TRANSCRIPT_CHAR_CAP = 24000

MAX_SUMMARY_CHARS = 4000  # özet metni tavanı (pencere bütçesini yutmasın)


def get_or_create_active_conversation(user_id):
    """Kullanıcının aktif (archived_at IS NULL) konuşmasını getir; yoksa oluştur.

    Bir-aktif-per-kullanıcı değişmezi kod seviyesinde korunur: premium.py
    kota deseniyle aynı şekilde User satırı kilitlenir ki eşzamanlı iki istek
    çift aktif konuşma yaratmasın (SQLite'ta with_for_update no-op — tek yazar)."""
    from app.extensions import db
    from app.models import CoachConversation, User

    from app.services import ai_consent
    ai_consent.fence_active(user_id)
    db.session.query(User.id).filter_by(id=user_id).with_for_update().first()
    conv = (CoachConversation.query
            .filter_by(user_id=user_id, archived_at=None)
            .order_by(CoachConversation.id.asc())
            .first())
    if conv is None:
        from app.services.coach_conversations import new_conversation
        conv = new_conversation(user_id)
    db.session.commit()  # kilidi bırak (conv varsa da yeni yaratıldıysa da)
    return conv


def archive_active_conversation(user_id):
    """Reset: aktif konuşmayı arşivle (SİLME — eski mesajlar güvenle saklanır).
    Arşivlenen konuşma sayısını döndürür (0 = zaten aktif konuşma yoktu)."""
    from datetime import datetime

    from app.extensions import db
    from app.models import CoachConversation

    count = (CoachConversation.query
             .filter_by(user_id=user_id, archived_at=None)
             .update({"archived_at": datetime.utcnow()}, synchronize_session=False))
    db.session.commit()
    return count


def recent_messages(user_id, limit=50):
    """Aktif konuşmanın son mesajları (eski→yeni) — GET /coach/history ve
    widget hidrasyonu için. Aktif konuşma yoksa boş liste."""
    from app.models import CoachConversation, CoachMessage

    conv = (CoachConversation.query
            .filter_by(user_id=user_id, archived_at=None)
            .order_by(CoachConversation.id.asc()).first())
    if conv is None:
        return None, []
    rows = (CoachMessage.query
            .filter_by(conversation_id=conv.id)
            .order_by(CoachMessage.id.desc())
            .limit(limit).all())
    return conv, list(reversed(rows))


def record_turn(conversation, question, answer, usage=None, interrupted=False,
                *, assistant_memory_eligible=False, display_kind=None, proposal_public_id=None):
    """Bir user+assistant turunu kalıcılaştır. usage: sağlayıcı yanıtındaki
    gerçek token sayıları ({'prompt_tokens': .., 'completion_tokens': ..}).

    Dönüş: (user_message, assistant_message) — BU çağrının yazdığı satırlar.
    Mobil taşıma (LP-09) yanıtını bunlardan kurar; konuşmayı yeniden okuyup
    "son iki satır" almak eşzamanlı başka bir turun satırlarını döndürebilirdi."""
    from app.extensions import db
    from app.models import CoachMessage

    # Display persistence is unconditional. Only an explicitly eligible reply
    # may acquire provenance; the current authenticated user input stays eligible.
    # D1 (LP21): a turn persisted inside an AI operation is its published
    # result; fenced FIRST (owner lock before any conversation row), so a
    # revoke acknowledged earlier keeps the reply out of the conversation.
    from app.services import ai_consent, coach_conversation_scope
    from app.services.plan_owner_lock import lock_plan_owner

    binding = coach_conversation_scope.current()
    owner_id = binding.owner if binding is not None else conversation.user_id
    try:
        operation = ai_consent.fence_active(owner_id)
        if binding is not None:
            if operation is None:
                lock_plan_owner(owner_id)
            coach_conversation_scope.require_live_origin(db.session.connection(), owner_id)
    except ai_consent.ConsentDenied:
        db.session.rollback()
        raise
    usage = usage or {}
    user_message = CoachMessage(
        conversation_id=conversation.id, role="user", content=question,
        token_estimate=estimate_tokens(question))
    assistant_message = CoachMessage(
        conversation_id=conversation.id, role="assistant", content=answer,
        token_estimate=estimate_tokens(answer),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        interrupted=bool(interrupted))
    db.session.add(user_message)
    db.session.add(assistant_message)
    db.session.flush()
    from app.services.coach_memory_provenance import mark_turn
    eligible_rows = [user_message]
    if assistant_memory_eligible is True:
        eligible_rows.append(assistant_message)
    mark_turn(conversation, eligible_rows)
    _mark_conversation_context(conversation, user_message, assistant_message,
                               interrupted=interrupted,
                               assistant_memory_eligible=assistant_memory_eligible,
                               display_kind=display_kind,
                               proposal_public_id=proposal_public_id)
    owner_id, reply_id = conversation.user_id, assistant_message.id
    db.session.commit()
    if not interrupted:
        # Product analytics v2: Coach adoption = committed, complete reply.
        # No prompt, reply, topic or model data. No-op unless the flag is ON.
        from app.services.product_analytics.emit import emit_authoritative
        emit_authoritative(owner_id, "axis_v2_coach_reply_completed", f"coach_message:{reply_id}")
    return user_message, assistant_message



def _mark_conversation_context(conversation, user_message, assistant_message, *,
                               interrupted, assistant_memory_eligible, display_kind,
                               proposal_public_id=None):
    """Coach conversations Phase 1: sign this turn for conversation-context
    replay. Only while AI_COACH_CONVERSATION_CONTEXT is ON and only inside a
    D1 Coach operation for this owner (its generation and the capabilities
    the turn captured are bound into the signature). An interrupted reply is
    never signed; display-only copy is signed as its marker kind, never as
    replayable text."""
    from flask import current_app
    if not current_app.config.get("AI_COACH_CONVERSATION_CONTEXT", False):
        return
    from app.services import ai_consent
    operation = ai_consent.current_operation()
    if (operation is None or operation.feature != "coach"
            or operation.owner != conversation.user_id):
        return
    from app.services.coach_memory_provenance import MARKER_KINDS, mark_context
    entries = [(user_message, "user")]
    if not interrupted:
        if assistant_memory_eligible is True:
            entries.append((assistant_message, "reply", _read_ref()))
        elif display_kind in MARKER_KINDS:
            ref = (_proposal_ref(conversation, operation.generation, proposal_public_id)
                   if display_kind == "proposal" else None)
            entries.append((assistant_message, display_kind, ref))
    mark_context(conversation, entries, operation.generation,
                 ai_consent.turn_capabilities_used())


def _read_ref():
    """#547 F-RBR-02: the saved plans this turn successfully read (domains)."""
    from app.services import coach_confirmation
    domains = coach_confirmation.turn_read_domains()
    return {"reads": domains} if domains else None


def _proposal_ref(conversation, generation, public_id):
    """#547 F-RBR-01: the durable proposal a proposal reply showed, or ``None``.

    ``public_id`` comes from the formatter that rendered the copy from that
    exact proposal (``coach_confirmation.bind_proposal``); nothing else is ever
    bound (a workout-log proposal, or copy without an id, stays unbound and is
    replayed as "outcome unknown"). The row is re-read under the owner lock
    ``record_turn`` already holds and bound only while it is still pending and
    stamped for this owner, THIS conversation (or unbound while conversations
    are not enforced) and this turn's D1 generation. Any fault -> unbound;
    persisting the turn never depends on it.
    """
    if not isinstance(public_id, str) or not public_id:
        return None
    try:
        from app.models import TrainingPlanConfirmationProposal
        from app.services import coach_conversation_lifecycle, coach_conversation_scope
        from app.services.plan_confirmation import STATUS_PENDING
        row = (TrainingPlanConfirmationProposal.query
               .filter_by(user_id=conversation.user_id, public_id=public_id).one_or_none())
        if row is None or row.status != STATUS_PENDING:
            return None
        payload = row.command_payload if isinstance(row.command_payload, dict) else {}
        stamp = payload.get(coach_conversation_scope.PAYLOAD_KEY)
        origins = ((conversation.id,) if coach_conversation_scope.enforced()
                   else (conversation.id, None))
        if (not isinstance(stamp, dict) or stamp.get("owner") != conversation.user_id
                or stamp.get("conversation") not in origins
                or coach_conversation_lifecycle.proposing_generation(
                    conversation.user_id, row) != generation):
            return None
        return {"proposal": row.id}
    except Exception as error:  # never fails the turn's persistence
        from flask import current_app
        current_app.logger.warning(
            "coach_context event=proposal_ref_unavailable error_type=%s", type(error).__name__)
        return None


def record_resolution_note(user_id, text, conversation_id=None):
    """Persist a direct Confirm/Cancel's terminal answer as ONE assistant row.

    #547 F-FQA-10. The button resolves a pending change without a Coach turn,
    so before this the conversation ended on the proposal's question even after
    the change was applied (and after a reload). ``text`` is the server's own
    deterministic, localized resolution copy (never model output). Display
    persistence only: no user row, no provenance mark (not memory-eligible),
    no usage, no analytics event, no summary. Written to the owner's EXISTING
    active conversation only (a proposal implies one); never creates one.
    The caller invokes it once, for a first resolution (never on a replay).
    Returns the row, or ``None`` when there is nothing to write into.
    """
    from app.extensions import db
    from app.models import CoachConversation, CoachMessage

    if not isinstance(text, str) or not text.strip():
        return None
    from app.services import ai_consent
    operation = ai_consent.fence_active(user_id)
    if conversation_id is not None:
        if operation is None:
            from app.services.plan_owner_lock import lock_plan_owner
            lock_plan_owner(user_id)
        # Coach conversations Phase 1: the note belongs to the conversation
        # the proposal was made in (it may not be the open one any more).
        conversation = (CoachConversation.query
                        .filter_by(user_id=user_id, id=conversation_id).first())
    else:
        conversation = (CoachConversation.query
                        .filter_by(user_id=user_id, archived_at=None)
                        .order_by(CoachConversation.id.asc()).first())
    if conversation is None:
        db.session.rollback()
        return None
    row = CoachMessage(conversation_id=conversation.id, role="assistant",
                       content=text, token_estimate=estimate_tokens(text))
    db.session.add(row)
    db.session.commit()
    return row


def _normalize_context_budget(budget):
    return max(budget, 0)


def build_context_window(conversation, budget=None):
    """Rolling context window: [KONUŞMA ÖZETİ notu] + en yeni mesajlardan
    geriye, token bütçesi dolana kadar (pruning: daha eskiler pencere DIŞI
    kalır — silinmez). OpenAI mesaj formatında (role/content) döner; Bedrock
    tarafı prompt_builder.build_anthropic_messages ile aynı listeyi işler.

    Bütçe aşımı KESİN engellenir: tek mesaj bile bütçeden büyükse kırpılır —
    'never exceed model token limits' (spec) buradaki üst sınırla başlar."""
    from app.config import AI_CONTEXT_TOKEN_BUDGET
    from app.models import CoachMessage

    if budget is None:
        budget = AI_CONTEXT_TOKEN_BUDGET
    budget = _normalize_context_budget(budget)

    from app.services.coach_memory_provenance import summary_text, trusted_rows
    summary = summary_text(conversation)
    note = None
    used = 0
    if summary:
        # Construct and cap the rendered note before allocating any row budget.
        note = {"role": "user",
                "content": f"[KONU\u015eMA \u00d6ZET\u0130 \u2014 \u00f6nceki turlar\u0131n \u00f6zeti]\n{summary}"}
        note["content"] = note["content"][:max(budget, 0) * CHARS_PER_TOKEN]
        used = estimate_tokens(note["content"])
    rows = (CoachMessage.query
            .filter(CoachMessage.conversation_id == conversation.id,
                    CoachMessage.id > (conversation.summarized_upto_id or 0))
            .order_by(CoachMessage.id.desc())
            .limit(HISTORY_FETCH_LIMIT).all())

    rows = trusted_rows(conversation, rows)
    window = []
    for m in rows:  # yeniden eskiye
        cost = m.token_estimate or estimate_tokens(m.content)
        if used + cost > budget:
            if window:
                break  # bütçe doldu — kalan eski turlar pencere dışı
            # Pencerede hiçbir şey yokken ilk (en yeni) mesaj bile sığmıyorsa
            # kırpıp al: bağlamsız kalmaktansa kesilmiş son tur daha iyi.
            remaining = budget - used
            if remaining > 0:
                content = m.content[:remaining * CHARS_PER_TOKEN]
                window.append({"role": m.role, "content": content})
            break
        window.append({"role": m.role, "content": m.content})
        used += cost
    window.reverse()

    # B15: Anthropic ardışık aynı-rol turlarında 400 verir (yarıda kesilen
    # stream'ler ardışık user turu bırakabilir) — birleştir.
    merged = []
    for msg in window:
        if merged and merged[-1]["role"] == msg["role"]:
            merged[-1]["content"] = f"{merged[-1]['content']}\n{msg['content']}"
        else:
            merged.append(dict(msg))

    if note is not None:
        # Özet, geçmişin başına kullanıcı-turu notu olarak girer (system'e değil:
        # Bedrock prompt-cache'lenen system bloğu değişken içerik istemez).
        if merged and merged[0]["role"] == "user":
            user_content = merged[0]["content"]
            rendered = f"{note['content']}\n\n{user_content}"
            other_used = sum(estimate_tokens(msg["content"]) for msg in merged[1:])
            if estimate_tokens(rendered) + other_used > budget:
                available_chars = max(
                    (budget - other_used) * CHARS_PER_TOKEN
                    - len(note["content"]) - len("\n\n"), 0)
                rendered = (f"{note['content']}\n\n{user_content[:available_chars]}"
                            if available_chars else note["content"])
            merged[0]["content"] = rendered
        else:
            merged.insert(0, note)
    # Consecutive-role merging adds newline separators after the source rows
    # were charged. Recheck the rendered output so every merge path honors the
    # context budget. Trim oldest mutable history text first, preserving a
    # rendered summary prefix when it shares the first user message.
    total = sum(estimate_tokens(msg["content"]) for msg in merged)
    summary_prefix = note["content"] if note is not None else ""
    for index, msg in enumerate(merged):
        if total <= budget:
            break
        content = msg["content"]
        protected = 0
        if index == 0 and summary_prefix and content.startswith(summary_prefix):
            protected = len(summary_prefix)
            if len(content) > protected and content[protected:].startswith("\n\n"):
                protected += 2
        removable = len(content) - protected
        if removable <= 0:
            continue
        trim_chars = min(removable, (total - budget) * CHARS_PER_TOKEN)
        msg["content"] = content[:protected] + content[protected + trim_chars:]
        total = sum(estimate_tokens(item["content"]) for item in merged)
    return merged


@_allowance_exempt("coach_summary")
def maybe_summarize(conversation):
    """Özetlenmemiş kuyruk AI_SUMMARY_TRIGGER_TOKENS'ı aşarsa eski turları tek
    hafif LLM çağrısıyla conversation.summary'ye katla. İstek başında lazy
    çalışır (WS8'de RQ arka-plan işine taşınacak). Hata sohbeti BOZMAZ:
    başarısızlıkta False döner, bir sonraki istekte yeniden denenir."""
    from app.services.ai_consent import memory_available
    if not memory_available(conversation.user_id):
        return False

    from flask import current_app

    from app.config import AI_SUMMARY_TRIGGER_TOKENS
    from app.extensions import db
    from app.models import CoachMessage

    from app.services.coach_memory_provenance import candidate_ids
    msgs = (CoachMessage.query
            .filter(CoachMessage.conversation_id == conversation.id,
                    CoachMessage.id.in_(candidate_ids(conversation)),
                    CoachMessage.id > (conversation.summarized_upto_id or 0))
            .order_by(CoachMessage.id.asc())
            .limit(HISTORY_FETCH_LIMIT * 2).all())
    from app.services.coach_memory_provenance import trusted_rows, summary_text, signed_summary
    msgs = trusted_rows(conversation, msgs)
    if len(msgs) <= SUMMARY_KEEP_RECENT:
        return False
    backlog = sum(m.token_estimate or estimate_tokens(m.content) for m in msgs)
    if backlog <= AI_SUMMARY_TRIGGER_TOKENS:
        return False

    candidates = msgs[:-SUMMARY_KEEP_RECENT]
    # Döküm tavanına sığan EN ESKİ mesajları katla; upto son katlanana ilerler.
    lines, chars, upto_id = [], 0, None
    for m in candidates:
        line = f"{'Kullanıcı' if m.role == 'user' else 'Koç'}: {m.content}"
        if lines and chars + len(line) > SUMMARY_TRANSCRIPT_CHAR_CAP:
            break
        lines.append(line)
        chars += len(line)
        upto_id = m.id
    if upto_id is None:
        return False

    from app.prompts.memory import SUMMARIZE_SYSTEM, build_summarize_prompt
    from app.services.ai import _openai_chat  # hafif yol (gpt-4o-mini)
    try:
        summary = _openai_chat(
            messages=[{"role": "user",
                       "content": build_summarize_prompt(summary_text(conversation),
                                                         "\n".join(lines))}],
            system_prompt=SUMMARIZE_SYSTEM,
            max_tokens=500,
            temperature=0.2,
            feature="summary",
        ).strip()
    except Exception:
        current_app.logger.warning("[MEMORY] konuşma özetleme başarısız", exc_info=True)
        return False
    if not summary:
        return False

    summary = summary[:MAX_SUMMARY_CHARS]
    conversation.summary = signed_summary(conversation, summary, upto_id)
    conversation.summary_tokens = estimate_tokens(summary)
    conversation.summarized_upto_id = upto_id
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("[MEMORY] özet commit başarısız", exc_info=True)
        return False
    return True
