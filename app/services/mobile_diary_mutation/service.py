"""Locked mutation boundary for the canonical nutrition ledger.

Named for the client that arrived first; it is the *only* ledger-mutation
authority, and the web correction transport (Sprint 13 PR4) reuses it rather
than growing a second set of semantics.
"""
import logging
from collections import namedtuple
from datetime import datetime
from types import SimpleNamespace

import s3_helper
from app.extensions import db
from app.models import MealLog, MealPhotoCleanup
from app.services import provider_retention
from app.services.mobile_nutrition.identity import (
    diary_entry_id,
    matches_diary_entry_id,
)
from app.services.mobile_nutrition.revision import (
    DiaryEntryRevisionState,
    diary_entry_revision,
    matches_diary_entry_revision,
)
from app.services.mobile_nutrition.serialization import logged_meal

from .commands import SLOT_LABELS, SetPortionCommand, SetSlotCommand


# Module logger, not `current_app.logger`: this boundary stays transport-free
# (guarded in tests/test_mobile_diary_mutation_architecture.py) and is called
# from both HTTP transports. Same convention `s3_helper` uses for its own
# object-store events, so orphan reports land beside the S3 warnings.
logger = logging.getLogger(__name__)


class EntryNotFound(Exception):
    pass


class DiaryPortionNotEditable(Exception):
    pass


class SummarizedDiaryEntry(Exception):
    """The entry's own FatSecret values already moved into the day total.

    Deleting it would leave its calories in the retained daily aggregate, which
    no longer records which entry they came from. Refused rather than
    corrupting the total (only reachable for an entry logged in the first
    minutes after midnight, on its own day; past days are read-only anyway).
    """


class StaleDiaryEntry(Exception):
    pass


class UnreleasableStoredObject(Exception):
    """The row points at a stored object this application may not delete.

    F14 fails **closed**: a ledger row whose photo reference is not one
    ``s3_helper`` minted cannot have its lifecycle closed, so the deletion is
    refused entirely. Neither orphaning the object silently nor guessing at a
    key is acceptable — database text must never become permission to delete an
    arbitrary object.
    """


class StoredObjectNotReleased(Exception):
    """The row is gone; releasing its owned object failed — but not silently.

    Durable outcome: **row deleted, object retained, cleanup intent retained**.
    The correction itself succeeded and is irreversible; the object is still
    there, and — the part that matters — the server still knows its exact key,
    because the intent was written inside the same transaction that deleted the
    row. So this is a *pending* release, not a lost one: the same request can be
    retried and will converge (:func:`delete_entry`), and
    :func:`drain_meal_photo_cleanups` finishes it without the user.

    Callers must not report success. A 204 here would say the lifecycle closed
    when it has not yet — the shape of F14 with a 204 in front of it.
    """


# One drained batch. Deliberately bounded: an operator command that walks an
# unbounded table is a command nobody dares run on production.
DEFAULT_CLEANUP_DRAIN_LIMIT = 200

#: What happened to one cleanup intent during a drain. ``status`` is one of
#: ``released`` (object gone, intent removed — the only terminal success),
#: ``released_intent_retained`` (object gone, intent removal failed; harmless,
#: the next run repeats an idempotent delete and clears it), ``failed`` (object
#: still there, intent kept for the next run) or ``unsafe_key`` (the stored key
#: no longer parses as one we minted — fail closed, never guess, keep the row).
CleanupOutcome = namedtuple(
    "CleanupOutcome", "cleanup_id user_id photo_key status error_type")


def _state(row):
    shown = provider_retention.published(row)  # what the diary publishes
    return DiaryEntryRevisionState(
        user_id=row.user_id,
        entry_id=row.id,
        meal_label=row.ogun,
        description=shown.yemekler,
        energy_kcal=shown.kalori,
        protein_g=shown.protein,
        carbohydrate_g=shown.karb,
        fat_g=shown.yag,
        diary_date=row.tarih,
        source=row.source,
        idempotency_key=row.idempotency_key,
        idempotency_fingerprint=row.idempotency_fingerprint,
        photo_key=row.photo_key,
        created_at=row.created_at,
    )


def _canonical_meal(row, secret, user_id):
    from app.services import food_display_locale
    shown = provider_retention.published(row)
    projected = SimpleNamespace(
        user_id=row.user_id,
        entry_id=row.id,
        meal_label=row.ogun,
        description=shown.yemekler,
        source=row.source,
        created_at=row.created_at,
        energy_kcal=shown.kalori,
        protein_g=shown.protein,
        carbohydrate_g=shown.karb,
        fat_g=shown.yag,
        diary_date=row.tarih,
        idempotency_key=row.idempotency_key,
        idempotency_fingerprint=row.idempotency_fingerprint,
        photo_key=row.photo_key,
        portion=provider_retention.editable_portion(row),
    )
    meal = logged_meal(
        projected,
        lambda entry_id: diary_entry_id(secret, user_id, entry_id),
        lambda entry: diary_entry_revision(secret, _state(row)),
    )

    meal.update(food_display_locale.meal_fields(row, shown, food_display_locale.current()))
    return meal


def entry_identity(row, secret):
    """The correction identity of one ledger row: ``(entry_token, revision)``.

    The single projection every transport reads. The web current-day payload
    needs exactly this to issue ``DELETE + If-Match`` and nothing more — no
    database id, no revision column, no storage key — and putting it beside the
    resolver that consumes it is what keeps one token algorithm and one
    revision algorithm in the repository.
    """
    return (diary_entry_id(secret, row.user_id, row.id),
            diary_entry_revision(secret, _state(row)))


def _resolve_entry_id(user_id, diary_date, entry_token, secret):
    candidates = (db.session.query(MealLog.id)
                  .filter_by(user_id=user_id, tarih=diary_date)
                  .all())
    resolved = None
    for (entry_id,) in candidates:
        if matches_diary_entry_id(secret, user_id, entry_id, entry_token):
            resolved = entry_id
    if resolved is None:
        raise EntryNotFound
    return resolved


def _locked_current_row(user_id, diary_date, entry_token, revision, secret):
    entry_id = _resolve_entry_id(user_id, diary_date, entry_token, secret)
    row = (MealLog.query
           .filter_by(id=entry_id, user_id=user_id, tarih=diary_date)
           .with_for_update()
           .one_or_none())
    if row is None:
        raise EntryNotFound
    if not matches_diary_entry_revision(secret, _state(row), revision):
        raise StaleDiaryEntry
    return row


def set_slot(user_id, diary_date, entry_token, revision, command, secret):
    if not isinstance(command, SetSlotCommand):
        raise TypeError("command must be SetSlotCommand")
    row = _locked_current_row(
        user_id, diary_date, entry_token, revision, secret)
    row.ogun = SLOT_LABELS[command.slot]
    db.session.flush()
    meal = _canonical_meal(row, secret, user_id)
    db.session.commit()
    return meal


def set_portion(user_id, diary_date, entry_token, revision, command, secret):
    from app.services import launch_food_search
    from app.services.provider_food_snapshot import ProviderPersistenceHeld, resolve_provider_food

    if not isinstance(command, SetPortionCommand):
        raise TypeError("command must be SetPortionCommand")
    row = _locked_current_row(user_id, diary_date, entry_token, revision, secret)
    current = provider_retention.editable_portion(row)
    if current is None:
        raise DiaryPortionNotEditable
    if not launch_food_search.discovery_source_available(row.source):
        raise ProviderPersistenceHeld
    basis = command.portion or current["basis"]
    # Release the row lock before provider I/O, then revalidate the owner,
    # revision and retention deadline under the lock before storing anything.
    db.session.rollback()
    snapshot = resolve_provider_food(
        current["provider"], current["food_id"], current["serving_id"],
        command.quantity, portion=basis)
    row = _locked_current_row(user_id, diary_date, entry_token, revision, secret)
    if provider_retention.editable_portion(row) != current:
        raise StaleDiaryEntry

    component = provider_retention.provider_component(
        snapshot.food_id, snapshot.serving_id, snapshot.quantity, portion=basis)
    provider_retention.stamp(row, [component], row.provider_acquired_at)
    row.yemekler = snapshot.description
    row.kalori = float(snapshot.nutrition.energy_kcal)
    row.protein = float(snapshot.nutrition.protein_g)
    row.karb = float(snapshot.nutrition.carbohydrate_g)
    row.yag = float(snapshot.nutrition.fat_g)
    db.session.flush()
    meal = _canonical_meal(row, secret, user_id)
    db.session.commit()
    return meal


def _forget_cleanup(cleanup_id):
    """Drop one settled cleanup intent, by primary key, tolerating absence.

    A primary-key ``DELETE`` rather than ``session.delete(obj)``: the retry path
    and the operator drain may release the same object concurrently, and the ORM
    unit of work raises when its ``DELETE`` matches zero rows. Zero rows here
    means *the other one got there first*, which is convergence, not failure.
    Filtering by the primary key is also what makes a concurrent drain
    structurally unable to clear a different intent.
    """
    (db.session.query(MealPhotoCleanup)
     .filter_by(id=cleanup_id)
     .delete(synchronize_session=False))
    db.session.commit()


def _claim_cleanup(cleanup_id):
    """Own the active release attempt for one cleanup intent, or stand down.

    ``SELECT … FOR UPDATE`` on the primary key is the single ownership
    mechanism. The MealLog row lock already admits one committer, so exactly
    one intent is written; this lock is what stops the *post-commit* actors
    (the winner's release, a same-request retry, a concurrent delete's retry
    path, the operator drain) from all independently calling DeleteObject for
    that one identity.

    The lock is on the cleanup intent, not the ledger row, and it is taken
    only after the MealLog delete has committed — S3 still does not run
    inside the ledger transaction. A waiter either inherits a still-pending
    row (the holder rolled back after an S3 failure) or sees no row (the
    holder settled it) and must not release again.
    """
    if cleanup_id is None:
        return None
    return (MealPhotoCleanup.query
            .filter_by(id=cleanup_id)
            .populate_existing()
            .with_for_update()
            .one_or_none())


def _release_owned_object(user_id, entry_id, photo_key, cleanup_id):
    """Release one owned object and, only then, retire its cleanup intent.

    Never inverted. Dropping the intent first would take the object's identity
    down with an S3 failure, which is F14 again. Failure therefore leaves the
    intent exactly where it is and the caller is told the lifecycle is open.

    The claim is taken before any object I/O. Two concurrent actors may both
    *observe* the same pending intent; only the claimant may call S3. A lost
    claim after the other actor settled is success: the lifecycle is already
    closed. A lost claim after the other actor failed inherits the durable
    intent and retries.
    """
    claimed = _claim_cleanup(cleanup_id)
    if claimed is None:
        db.session.rollback()
        return
    try:
        s3_helper.delete_meal_photo(claimed.photo_key, claimed.user_id)
    except Exception as error:
        # Release the claim without dropping the intent. The key is the only
        # thing that makes this actionable, and it is an internal object
        # identifier - not a credential and not a presigned URL. Meal text,
        # macros and image bytes stay out of the log. The object is NOT
        # orphaned: `cleanup_id` names it durably.
        db.session.rollback()
        logger.error(
            "[DIARY] event=meal_photo_release_pending user_id=%s entry_id=%s "
            "key=%s cleanup_id=%s error_type=%s",
            user_id, entry_id, photo_key, cleanup_id, type(error).__name__)
        raise StoredObjectNotReleased from error
    try:
        _forget_cleanup(cleanup_id)
    except Exception as error:
        # The object IS gone and the ledger IS corrected, so the request
        # succeeded; only our own bookkeeping row survives. S3 DeleteObject is
        # idempotent, so the next retry or drain repeats a harmless delete and
        # clears it. Reporting failure here would be the false-negative twin of
        # reporting success while the object is still there.
        db.session.rollback()
        logger.warning(
            "[DIARY] event=meal_photo_cleanup_record_retained user_id=%s "
            "cleanup_id=%s error_type=%s",
            user_id, cleanup_id, type(error).__name__)


def _pending_cleanup(user_id, diary_date, entry_token, revision, secret):
    """The cleanup intent an already-committed correction left behind, if any.

    Resolution is the ledger's own algorithm (`_resolve_entry_id`) applied to
    the surviving durable identity: the intent stores the deleted ``MealLog.id``
    so the same owner-bound ``matches_diary_entry_id`` digest recognises the
    same opaque token. No second token algorithm, and the scan is user-scoped by
    construction, so one account's token can never name another account's
    pending release.

    Day and revision are re-checked for the reason the live path checks them:
    this is the *same* request arriving again and it must not become a weaker
    one. Without the stored revision the precondition would silently accept any
    ``If-Match`` the moment the row was gone.
    """
    candidates = (MealPhotoCleanup.query
                  .filter_by(user_id=user_id, diary_date=diary_date)
                  .all())
    for record in candidates:
        if matches_diary_entry_id(
                secret, user_id, record.entry_id, entry_token):
            if record.entry_revision != revision:
                raise StaleDiaryEntry
            return record
    return None


def delete_entry(user_id, diary_date, entry_token, revision, secret):
    """Hard-delete one current-day row and close the resources it owns (F14).

    ORDERING - the load-bearing decision. The database delete **commits first**;
    the object is released only afterwards. PostgreSQL and S3 cannot share a
    transaction, so one of the two failure shapes has to be chosen:

    * commit-then-release (this one) can leave a released row's object behind;
    * release-then-commit can leave a **surviving row pointing at a deleted
      object**, which Sprint 13's rollback plan says must never exist.

    The second is unrecoverable from the user's side, so the first is taken.
    The row lock is released by the commit, so no lock is held across the S3
    network round-trip.

    DURABILITY - what makes that ordering survivable. Committing the row delete
    while recording nothing would destroy the object's *identity*: the key
    carries a random uuid4 that no amount of token arithmetic reconstructs, so a
    failed release would leave behind an object nothing could ever name again.
    The same transaction that deletes the row therefore also writes a
    ``MealPhotoCleanup`` intent. Two state transitions, one commit - a failure
    of either leaves the row present, no intent, and S3 untouched.

    Only after that commit is the object released and the intent retired.
    Everything that can go wrong from there leaves the intent standing, and the
    intent is enough to finish the job later:

    * S3 failure  -> ``StoredObjectNotReleased``; row gone, object retained,
      intent retained. Retrying this exact request converges (below), and
      `drain_meal_photo_cleanups` converges without the user.
    * DB failure  -> raised before any object call; nothing is released.
    * concurrent  -> the MealLog row lock lets exactly one caller reach the
      commit, so exactly one intent is written. The cleanup-row claim then
      lets exactly one post-commit actor own the active release; a loser of
      that claim either inherits a still-pending intent or finds it settled.
    * no photo    -> no intent, no object call at all.

    RETRY. Once the row is gone the token resolves to nothing, so a plain
    ``EntryNotFound`` would strand the caller on a request that is genuinely
    still unfinished. The pending intent is consulted first: if this user has
    one for this exact entry, day and revision, the release is retried and
    success is returned. A genuinely absent entry with no pending intent still
    raises ``EntryNotFound``.
    """
    try:
        row = _locked_current_row(
            user_id, diary_date, entry_token, revision, secret)
    except EntryNotFound:
        pending = _pending_cleanup(
            user_id, diary_date, entry_token, revision, secret)
        if pending is None:
            raise
        _release_owned_object(
            pending.user_id, pending.entry_id, pending.photo_key, pending.id)
        return
    if (provider_retention.is_due(row) and provider_retention.is_single_item(row)
            and not provider_retention.is_legacy_provider(row)):
        # Its value is (or is about to be) part of the day total only.
        db.session.rollback()
        raise SummarizedDiaryEntry
    photo_key = row.photo_key
    entry_id = row.id
    if photo_key and not s3_helper.meal_photo_key_is_deletable(
            photo_key, user_id):
        db.session.rollback()
        raise UnreleasableStoredObject
    cleanup = None
    if photo_key:
        cleanup = MealPhotoCleanup(
            user_id=user_id,
            entry_id=entry_id,
            photo_key=photo_key,
            entry_revision=revision,
            diary_date=diary_date,
            created_at=datetime.utcnow(),
        )
        db.session.add(cleanup)
    db.session.delete(row)
    # One flush, so the intent INSERT and the row DELETE are the same unit of
    # work, and so the intent id is readable without a post-commit refresh.
    db.session.flush()
    cleanup_id = cleanup.id if cleanup is not None else None
    db.session.commit()
    if not photo_key:
        return
    _release_owned_object(user_id, entry_id, photo_key, cleanup_id)


def drain_meal_photo_cleanups(limit=DEFAULT_CLEANUP_DRAIN_LIMIT):
    """Finish the releases that committed corrections could not finish (F14).

    The operational half of the lifecycle. Without it a pending intent would
    depend on the user happening to retry, and durable knowledge of an object
    nobody will ever act on closes nothing.

    Safe to run repeatedly, and safe to run beside a user retry:

    * every stored key is re-validated *here* rather than trusted because it was
      valid when written - an unparseable key is reported and left alone, never
      guessed at;
    * the cleanup-row claim is taken before any object I/O, so a retry racing
      this drain cannot both independently release the same identity;
    * only an intent whose object is actually gone is removed, and it is removed
      by primary key, so a concurrent worker can never clear a different one;
    * a failure keeps its intent for the next run.

    Returns one `CleanupOutcome` per intent examined.
    """
    batch = [
        (record.id, record.user_id, record.photo_key)
        for record in (MealPhotoCleanup.query
                       .order_by(MealPhotoCleanup.created_at.asc(),
                                 MealPhotoCleanup.id.asc())
                       .limit(limit)
                       .all())
    ]
    # Read the batch out as plain tuples: the loop commits, which expires every
    # attached instance, and a later attribute read on a row another worker
    # already deleted would raise instead of converging.
    db.session.expunge_all()

    outcomes = []
    for cleanup_id, user_id, photo_key in batch:
        claimed = _claim_cleanup(cleanup_id)
        if claimed is None:
            db.session.rollback()
            continue
        if not s3_helper.meal_photo_key_is_deletable(
                claimed.photo_key, claimed.user_id):
            # Only reachable if the stored key was corrupted after the fact.
            # Fail closed and keep the row: an operator can still read the exact
            # string, and no guess is ever turned into a delete.
            db.session.rollback()
            logger.error(
                "[DIARY] event=meal_photo_cleanup_unsafe_key cleanup_id=%s "
                "user_id=%s", cleanup_id, user_id)
            outcomes.append(CleanupOutcome(
                cleanup_id, user_id, photo_key, "unsafe_key", None))
            continue
        try:
            s3_helper.delete_meal_photo(claimed.photo_key, claimed.user_id)
        except Exception as error:
            db.session.rollback()
            logger.warning(
                "[DIARY] event=meal_photo_cleanup_failed cleanup_id=%s "
                "user_id=%s error_type=%s",
                cleanup_id, user_id, type(error).__name__)
            outcomes.append(CleanupOutcome(
                cleanup_id, user_id, photo_key, "failed",
                type(error).__name__))
            continue
        try:
            _forget_cleanup(cleanup_id)
        except Exception as error:
            db.session.rollback()
            outcomes.append(CleanupOutcome(
                cleanup_id, user_id, photo_key, "released_intent_retained",
                type(error).__name__))
            continue
        outcomes.append(CleanupOutcome(
            cleanup_id, user_id, photo_key, "released", None))
    return outcomes
