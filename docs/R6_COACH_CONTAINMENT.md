# R6 loaded Coach containment → reviewed Coach profile

**2026-12-11 (AXISAI-FULL-COACH-R6-RECOVERY-01, founder FD1/FD3):** the protected
actors no longer prove "plan tools always closed". They prove that the loaded
Coach state equals this revision's reviewed source profile,
`scripts/r6_coach_attestation.py` `PLAN_TOOLS_ACTIVE` (now `True`, wire version
`r6-coach-profile-v2`). The profile reaches the slot web and the main worker as a
Compose `environment` literal of the same revision, which outranks the shared
`.env`; the release never writes `.env` (it stays `0`), so a previous revision
recreated from its own Compose file keeps its own closed profile. Protected
actors latch the guard at load (`r6_runtime_admission.latch_coach_profile`:
profile AND loaded flag `True`); the guard is open only while that latch and the
loaded literal `True` hold. A loaded flag that is not exactly the profile
(missing, `False`, `1`, `"1"`, …) refuses the attestation, the worker start and
registration opening. Changing the profile is a reviewed source change of the
constant and both Compose literals, never a flag flip. User authority is
unchanged: separate capability consent, confirm-all, CapabilityAuthority at every
write (docs/COACH_CAPABILITY_AUTHORITY.md). Tests
`tests/test_r6_full_coach_profile*.py`. Sections below describe the original
containment; read "False" there as "the reviewed profile".


**SOURCE_READY** means independent review and all exact-head source CI passed. **LIVE_VERIFIED** requires a separately approved release and fresh production evidence from the pair that actually serves it. Keep source merge and production deployment on HOLD under the source-only decision.

## What the proof measures

The registry resolves `AI_COACH_PLAN_MUTATION_TOOLS_ENABLED` into Flask config during factory initialization. Gunicorn's single, non-preloaded serving child reads that config in its own app context. The worker initializes the actual `app.jobs.tasks._worker_app` through `_in_app_context` before heartbeat or queue consumption. RQ work horses inherit the cached app. The protected worker rejects SimpleWorker. Its boot-time read-only schema and ACL checks use the real pool, which it disposes before fork. The on-demand worker challenge rechecks the cache pointer and the loaded flag and guard without reopening that pool. The web challenge checks the live schema through the serving pool.

Both processes require the reviewed profile literal (`PLAN_TOOLS_ACTIVE`) in loaded config and the same result from `plan_mutation_tools_enabled()`. The same guard fences provider tool publication, execution and proposal and confirmation paths. On protected actors a later change of the loaded flag can only close it. Ordinary actors retain the existing guard behavior. The private Unix socket is mode 0600 and accepts an unpredictable challenge. The host verifier checks its Linux peer PID and namespace process lineage and start ticks around the read. The host then checks Docker container ID, immutable image, start time, health, restart count and OOM status on both sides of each read. It joins the result to the approved source SHA/tree and schema heads and verifies canonical slot and route and both inventories around pair collection. The exact proof only exposes source and process identities, a boot hash, schema heads and two Boolean fields per app. The listener omits environment, app or health payloads, credentials, raw latch nonces, exceptions, and user data.

## Before source merge or approval

1. The source-only check found [deployment run 44469424378](https://github.com/yusufbesirarslan/fitness-coach/actions/runs/44469424378), attempt 1, waiting for production at main SHA `744ca3b20ada0b82be982072979f6b1a79b58995`. Treat it as a competing unbound release. Keep it unapproved. Before any future source GO, the founder must record its disposition and verify no running or queued competing deploy, protected host command or host lock holder. A later candidate's supersession gate requires readback.
2. GitHub's production environment `20776745402` reported one required reviewer, self-review prevention disabled, and a main-only deployment branch policy. Preserve the protected workflow's main-push CI, exact workflow SHA, environment gate, OIDC, protected controller and host lock. Require an independent human decision before any approval and explicitly verify reviewer identity and admin bypass settings. PR CI cannot exercise production approval.
3. Strict F3 remains a hold. The retained D2b staging drill's last founder record showed ALARM. Current live state is unverified in this source task. The authorized founder must obtain a fresh complete metric/composite inventory and alarm history, compare the production retry signal with the reviewed binding, and disposition the retained staging fixture. Any ALARM, missing required evidence, or alarm exemption keeps HOLD.
4. Review the complete serving-to-candidate delta and manifest, including the qualified #545 ancestry and the separate Coach delta. Record hashes for both reviewed file lists, the exact merged main SHA and tree, migration subtree and full head set, runtime checker and deploy workflow. A different final main SHA requires a new binding and green exact-main push CI. Record exact protected environment, deployment run, attempt and job, approved production host/DB, route and schema, exact built or retained image, and expected prior actor identities. For same-head or repair apply, retain the reviewed recovery profile, receipt, snapshot and authority bindings in [the repair handoff](R6_REPAIR_SHA_HANDOFF.md). The prior founder's one-shot checker requires an approved strict F3 and recovery profile, plus the mandatory Coach acceptance step below, before it can report PASS.

## Separately authorized live acceptance

1. Verify the preflight bindings, snapshot availability, capability fence/floor and approved phase using the existing locked controller and strict one-shot journal. Prove the old actors closed in the prescribed sequence. Resolve any pre-existing pending-proposal risk under the strict approved release plan. Use passive read-only aggregate checks.
2. The protected transaction checks the exact candidate web process before routing to it. The protected worker must initialize the cached app and prove containment before consuming work. Both guards are already closed when either actor can serve or consume. The transaction checks the routed pair with the retired nginx generation, ACLs and registration closed. It rechecks that pair immediately before and after opening registration. Process recreation at any check fails the transaction. After retirement and capability activation, it rechecks both actors before emitting `coach-containment-proven` and `release-complete`.
3. For `post`, `watch1` at +60 minutes and `watch2` at +24 hours, first verify the actual candidate main/tree, successful push CI and the exact successful protected deployment attempt/job, including the appropriate recovery parser. Use `scripts.r6_coach_acceptance.deployment_digest(exact_job_log, SHA, SLOT)` to extract the single ordered success digest. Use only the externally approved image and schema heads and the canonical route from the release binding. Include the following reader **in the same authorized read-only host observation** with a fresh 32-hex challenge for each phase. Execute from the verified source checkout using the existing approved host identity and Docker/route read authority.

   ```bash
   python3 -m scripts.r6_coach_acceptance \
     --deploy-dir "$DEPLOY_DIR" --main-project "$COMPOSE_PROJECT" \
     --revision "$SHA" --tree "$TREE" --image "$IMAGE_ID" --slot "$SLOT" \
     --head "$SCHEMA_HEAD" --digest "$DEPLOY_LOG_DIGEST" --challenge "$PHASE_CHALLENGE"
   ```

   `$DEPLOY_DIR` is the canonical absolute path of that checkout, with no symlink, `.`, `..`, repeated or trailing slash. Its basename is `$COMPOSE_PROJECT`. The reader module must load from it, its HEAD must be `$SHA` and its tracked `scripts/` must be unmodified. The reader modules it loads must also be files directly under `$DEPLOY_DIR/scripts`. Tracked or untracked changes under `scripts/` refuse the read. The reader uses this checkout as the slot-runtime context, which is the slot runtime's own default `--deploy-dir`. Any other directory exits `R6_COACH_LIVE_ACCEPTANCE_UNPROVEN` before any Docker or route read. The only host reads before that refusal are two local read-only `git --no-optional-locks` queries. The reader once passed `.` as the context, which the slot runtime refuses ("deploy dir must be absolute"). `tests/test_r6_coach_acceptance_cli.py` runs this exact CLI against the real slot runtime with synthetic `docker` and `sudo`.

   Repeat `--head` for each approved head. Accept output only from that exact successful invocation. Feed it to `verify_observation(report, approved_binding, DEPLOY_LOG_DIGEST, PHASE_CHALLENGE, invocation_started, invocation_ended)` and propagate any exception as a failed phase. Use the authenticated invocation's UTC start and end, both inside the authorized window. The verifier checks the challenge hash, exact schema and identities, and the deployed fingerprint. The outer checker must also prove nginx generation/route, old actor absence, DB identity/schema, Redis identity, floor, snapshot, original journal, registration, health and strict alarms using its existing gates. Preserve only allowed evidence. A spare `post2` uses its own authorization and invocation. For uncertain host command delivery read the existing invocation.
4. Confirm that every Coach mutation applied since old-pair closure and since release commit has a confirmed proposal (Nutrition: an applied edit operation) or is an explicit supported undo, using aggregate counts only. Keep counts and timestamps, with no row export or live mutation requests. Any conflicting identity, unexpected tool publication or mutation, timeout, missing output, alarm, boot change or check failure keeps the phase on HOLD. Only the separately authorized successful live chain supports LIVE_VERIFIED.

## Live source and route binding

Image identity covers the immutable layers. The loaded proof assumes trusted host and workload execution, and application executable directories can be writable in a container's upper layer. Bind read-only mount and executable-overlay checks for both exact actors into the separately approved pre-registration gate and repeat them at each live observation. Verify only approved revision-bound mounts and executable state matching the reviewed image, including the app package, Python entrypoints, Gunicorn configuration, scripts, migrations and runtime dependencies. Apply the same check to any retained actor. Record the result and actor identities without exporting file contents. Executable drift or unreadable evidence holds acceptance. The process-local Coach guard is already closed when the protected candidate web is first routed.

In the same authorized `post` or `watch` invocation, verify before and after the Coach read that the exact web actor owns the approved loopback mapping, the worker has no application listener, and the canonical route, active include and ingress configuration agree. Require stable nginx process identities and an explicit zero retiring-worker count from the trusted nginx classifier. Use the existing all-origin and ingress checks. Freeze competing release and route changes for the observation window and verify both host and route locks are idle around the read. The read-only phase does not acquire new command or route authority. Any identity, origin, configuration, lock or generation ambiguity holds the phase. Bind the complete outer checker and probe hashes before live approval.

## Failure and rollback

Before old actor closure, abort under the protected controller and preserve the previously proven pair. After closure and before commit, keep candidate registration closed and preserve the recovery receipts and snapshot. The existing forward-only failure path forbids restarting the old actors, reusing the old port or undoing the schema. Use the applicable same-head or repair-SHA runbook only under a separately approved exact attempt. After commit, failed proof is committed residue or a live incident. Keep acceptance on HOLD, preserve the observed state and escalate to the founder and incident owner for authorized containment or forward recovery. Never change the Coach profile outside a reviewed source release, restore an unproven old image, or clean up proposal or mutation history to make a gate pass.
