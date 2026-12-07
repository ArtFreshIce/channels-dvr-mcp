"""Plans, approvals and execution (DESIGN.md sections 5.3, 6 and 7.2).

Invariants enforced here:

* ``prepare`` never mutates the DVR. It stores an immutable plan locally.
* ``execute`` takes no payload: it runs exactly the stored plan, and only after an operator
  approval made through the local CLI (never through MCP) that matches the plan hash,
  principal, DVR fingerprint and revision.
* Gate order: policy -> capability verification -> idempotency -> plan state/approval ->
  fresh re-read (STALE_PLAN) -> atomic journal ``executing`` + approval consumption -> single
  dispatch -> postcondition re-read. A 2xx alone is never success.
* Any ambiguity after dispatch yields ``unknown``; a write is never resubmitted to resolve it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from ..api.capabilities import (
    CAP_CREATE,
    IMPLEMENTED_ACTIONS,
    CapabilityRegistry,
)
from ..api.client import WriteGrant
from ..api.private import PrivateApi, RawPass, criteria_fingerprint
from ..config import Action, Settings
from ..errors import ChannelsError, ErrorCode, OutcomeUnknownError
from ..logging import LOGGER_NAME, log_event
from ..models.tools import (
    CreatePassInput,
)
from ..policy import Policy, Principal
from ..state.database import OperationRow, PlanRow, StateStore, canonical_json
from ..timeutil import format_utc
from .duplicates import DuplicateService
from .guide import GuideService
from .library import LibraryService
from .passes import PassService, to_pass

_log = logging.getLogger(LOGGER_NAME)

PLAN_TTL_SECONDS = 300
PREVIEW_SAMPLE = 10
PREVIEW_MAX_AIRINGS = 2000


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()[:32]


def create_body(change: CreatePassInput) -> dict[str, Any]:
    """The only request body this server ever sends to /dvr/rules/new (illustrated in section 3.3)."""
    eq: dict[str, Any] = {"SeriesID": change.series_id}
    if change.new_only:
        eq["Tags"] = "New"
    return {
        "Name": change.name,
        "EQ": eq,
        "PaddingStart": change.padding_start_seconds,
        "PaddingEnd": change.padding_end_seconds,
    }


class OperationsService:
    def __init__(
        self,
        *,
        settings: Settings,
        store: StateStore | None,
        registry: CapabilityRegistry,
        private_api: PrivateApi,
        passes: PassService,
        duplicates: DuplicateService,
        library: LibraryService,
        guide: GuideService,
        policy: Policy,
        clock: Any = time.time,
    ) -> None:
        self._settings = settings
        self._store = store
        self._registry = registry
        self._private = private_api
        self._passes = passes
        self._duplicates = duplicates
        self._library = library
        self._guide = guide
        self._policy = policy
        self._clock = clock

    # -- helpers -------------------------------------------------------------------------

    def _need_store(self) -> StateStore:
        if self._store is None:
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                "Plans need state_dir to be configured.",
                details={"capability": "state"},
            )
        return self._store

    async def _audit(self, event: str, principal: Principal | None, **detail: Any) -> None:
        if self._store is not None:
            await self._store.audit(event, principal.pseudonym if principal else None, detail)

    def _execution_status(self, principal: Principal, action: Action) -> list[dict[str, str]]:
        try:
            self._policy.check_execute(principal, action)
        except ChannelsError as exc:
            return [{"code": exc.code.value, "message": exc.message}]
        return []

    @staticmethod
    def _dup_scope(passes: list[RawPass], series_id: str) -> list[RawPass]:
        return [p for p in passes if p.series_id == series_id or p.series_id is None]

    @staticmethod
    def _dup_hash(scope: list[RawPass]) -> str:
        return _sha(sorted((p.id or "", p.revision_hash) for p in scope))

    def _plan_revision(self, body_hash: str, dup_hash: str) -> str:
        records = sorted(r.id for r in self._registry._valid_records())
        return _sha({"body": body_hash, "dup": dup_hash, "verifications": records})

    # -- prepare -------------------------------------------------------------------------

    async def prepare(self, principal: Principal, change: Any) -> dict[str, Any]:
        store = self._need_store()
        action = Action(change.action)
        if action not in IMPLEMENTED_ACTIONS:
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                self._registry.action_blockers(action)[0],
                details={"action": action.value, "evidence": "H"},
            )
        if not isinstance(change, CreatePassInput):  # pragma: no cover - guarded above
            raise ChannelsError(ErrorCode.UNSUPPORTED_CAPABILITY, "Unsupported action.")
        if self._settings.private_api_profile is None:
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                "create_pass needs private_api_profile to be configured.",
                details={"capability": CAP_CREATE},
            )
        await self._registry.refresh()
        return await self._prepare_create(store, principal, change)

    async def _prepare_create(
        self, store: StateStore, principal: Principal, change: CreatePassInput
    ) -> dict[str, Any]:
        body = create_body(change)
        tags = ["New"] if change.new_only else []
        fingerprint = criteria_fingerprint(change.series_id, tags)

        # Fresh (uncached) read: prepare also establishes what execution will re-verify.
        passes, _skipped, _ = await self._passes.fetch(fresh=True)
        exact = [p for p in passes if p.fingerprint == fingerprint and not p.has_unsupported_fields]
        if exact:
            return {
                "status": "already_exists",
                "plan_id": None,
                "executable": False,
                "existing_pass_id": exact[0].id,
                "existing_pass": to_pass(exact[0]).model_dump(mode="json"),
                "note": "An identical pass already exists; no change is needed.",
            }
        scope = self._dup_scope(passes, change.series_id)
        possible = [p for p in scope if p.series_id == change.series_id]
        unparseable = [p for p in scope if p.series_id is None]
        dup_hash = self._dup_hash(scope)

        report = await self._duplicates.check(
            series_id=change.series_id, title=change.name, fresh_passes=passes
        )
        preview = await self._preview(body, change)
        blockers: list[str] = []
        if preview["mode"] != "server_rule_test":
            blockers.append("server_preview_unverified")
        if not self._registry.is_verified(CAP_CREATE):
            blockers.append("create_unverified")
        observed = self._registry.observed_defaults()
        retention: dict[str, Any]
        if observed is None:
            blockers.append("retention_defaults_unknown")
            retention = {
                "known": False,
                "note": "The DVR's effective retention/keep defaults for a new pass have not been "
                "captured. Run `channels-dvr-mcp verify --exercise-create` on a test pass.",
            }
        else:
            retention = {
                "known": True,
                "source": "local_verification",
                "observed_settings_on_verification_pass": observed,
                "note": "Settings the DVR applied by default to a pass created by the verification "
                "run; they will likely apply to this pass too.",
            }
        if preview.get("failed"):
            blockers.append("preview_failed")

        body_hash = _sha(body)
        revision = self._plan_revision(body_hash, dup_hash)
        now = self._clock()
        plan_id = str(uuid.uuid4())
        risk = "elevated" if (possible or unparseable or report.verdict != "none_found") else "low"
        executable = not blockers
        unknown_effects = [
            "How many recordings this pass produces depends on future guide data and tuner availability.",
            "Channels DVR applies its own scheduling and duplicate rules.",
        ]
        if not retention["known"]:
            unknown_effects.append("Automatic deletion / keep-count defaults are unknown.")
        result: dict[str, Any] = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {"series_id": change.series_id, "name": change.name},
            "diff": {
                "before": None,
                "after": {
                    "name": change.name,
                    "criteria": {"series_id": change.series_id, "tags": tags},
                    "paused": False,
                    "padding_start_seconds": change.padding_start_seconds,
                    "padding_end_seconds": change.padding_end_seconds,
                },
            },
            "affected_jobs": preview.pop("affected_jobs", []),
            "duplicate_findings": report.model_dump(mode="json"),
            "possible_duplicate_passes": [
                to_pass(p).model_dump(mode="json") for p in [*possible, *unparseable]
            ][:20],
            "preview": preview,
            "retention": retention,
            "known_effects": [
                f"Creates one series pass named {change.name!r} for SeriesID {change.series_id}."
            ],
            "unknown_effects": unknown_effects,
            "risk": risk,
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await store.create_plan(
            plan_id=plan_id,
            principal=principal.key,
            dvr_fingerprint=self._registry.fingerprint,
            action=change.action,
            body=body,
            body_hash=body_hash,
            result=result,
            revision_hash=revision,
            dup_hash=dup_hash,
            executable=executable,
            blockers=blockers,
            created_at=now,
            expires_at=now + PLAN_TTL_SECONDS,
        )
        await self._audit("plan_prepared", principal, plan_id=plan_id, action=change.action)
        return self._decorate(result, principal, Action.CREATE_PASS, "prepared")

    def _decorate(
        self, result: dict[str, Any], principal: Principal, action: Action, state: str
    ) -> dict[str, Any]:
        out = dict(result)
        out["state"] = state
        exec_blockers = self._execution_status(principal, action)
        out["execution_available"] = bool(result.get("executable")) and not exec_blockers
        out["execution_blockers"] = exec_blockers
        if result.get("plan_id") and state == "prepared":
            # Same --config / CHANNELS_* as the server is required so state_dir matches.
            out["approval_command"] = (
                f"channels-dvr-mcp --config <same-config-as-server> approve {result['plan_id']}"
            )
            out["approval_hint"] = (
                "Run approve with the same configuration file or CHANNELS_* environment the "
                "MCP server uses (especially state_dir and dvr_url)."
            )
        return out

    async def _preview(self, body: dict[str, Any], change: CreatePassInput) -> dict[str, Any]:
        """Server rule-test preview when verified; otherwise a clearly-labelled local estimate."""
        recorded_ids: set[str] = set()
        notes: list[str] = []
        try:
            recs, _, _, _ = await self._library.all_recordings()
            recorded_ids |= {r.program_id for r in recs if r.program_id}
        except ChannelsError:
            notes.append("recordings library unavailable for already-recorded check")
        try:
            history, _ = await self._private.list_program_ids()
            recorded_ids |= history
        except ChannelsError:
            notes.append("recorded-program history unavailable")
        scheduled: dict[str, str] = {}
        try:
            jobs, _ = await self._library.all_jobs()
            scheduled = {j.program_id: j.id for j in jobs if j.program_id}
        except ChannelsError:
            notes.append("scheduled jobs unavailable for already-scheduled check")

        airings: list[tuple[Any, str | None]] = []  # (GuideAiringWire, channel)
        mode = "unavailable"
        complete = False
        coverage_start: str | None = None
        coverage_end: str | None = None
        failed = False
        if self._registry.preview_enabled():
            try:
                wires = await self._private.rule_test(body)
                airings = [(w, None) for w in wires[:PREVIEW_MAX_AIRINGS]]
                mode = "server_rule_test"
                complete = len(wires) <= PREVIEW_MAX_AIRINGS
                notes.append("Matches are guide matches, not a promise that all will be recorded.")
            except ChannelsError as exc:
                failed = True
                notes.append(f"server preview failed: {exc.code.value}")
        if mode == "unavailable":
            try:
                now = datetime.now(UTC).replace(microsecond=0)
                pairs, meta = await self._guide.fetch_window(
                    now, now + timedelta(days=7), fresh=True
                )
                airings = [
                    (w, c.Number or c.ChannelID)
                    for c, w in pairs
                    if w.SeriesID == change.series_id and (not change.new_only or "New" in w.Tags)
                ]
                mode = "local_estimate"
                complete = meta.complete
                coverage_start, coverage_end = meta.coverage_start, meta.coverage_end
                notes.append(
                    "local_estimate: derived from the next 7 days of guide data; it cannot satisfy "
                    "the create-pass execution gate."
                )
            except ChannelsError as exc:
                failed = True
                notes.append(f"guide estimate unavailable: {exc.code.value}")

        from ..models.wire import GuideAiringWire  # local import keeps the module header small
        from ..timeutil import normalize_epoch

        samples: list[dict[str, Any]] = []
        times: list[datetime] = []
        already_recorded = already_scheduled = unknown_meta = 0
        affected: list[str] = []
        for wire, channel in airings:
            assert isinstance(wire, GuideAiringWire)
            start = normalize_epoch("guide", "Time", wire.Time)
            if start is not None:
                times.append(start)
            if not wire.ProgramID:
                unknown_meta += 1
            elif wire.ProgramID in recorded_ids:
                already_recorded += 1
            if wire.ProgramID and wire.ProgramID in scheduled:
                already_scheduled += 1
                if scheduled[wire.ProgramID] not in affected and len(affected) < 20:
                    affected.append(scheduled[wire.ProgramID])
            if len(samples) < PREVIEW_SAMPLE:
                samples.append(
                    {
                        "title": wire.Title,
                        "episode_title": wire.EpisodeTitle,
                        "start_at": format_utc(start),
                        "channel": channel,
                        "program_id": wire.ProgramID,
                    }
                )
        if times and mode == "server_rule_test":
            coverage_start, coverage_end = format_utc(min(times)), format_utc(max(times))
        return {
            "mode": mode,
            "match_count": len(airings),
            "samples": samples,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "already_recorded_count": already_recorded,
            "already_scheduled_count": already_scheduled,
            "unknown_metadata_count": unknown_meta,
            "complete": complete,
            "failed": failed,
            "notes": notes,
            "affected_jobs": affected,
        }

    # -- plan / operation reads ----------------------------------------------------------

    async def _own_plan(self, principal: Principal, plan_id: str) -> PlanRow:
        store = self._need_store()
        plan = await store.get_plan(plan_id)
        if plan is None or plan.principal != principal.key:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such plan.")
        if plan.state in ("prepared", "approved") and plan.expires_at <= self._clock():
            await store.set_plan_state(plan.id, "expired", ("prepared", "approved"))
            plan = await store.get_plan(plan_id) or plan
        return plan

    async def get_plan(self, principal: Principal, plan_id: str) -> dict[str, Any]:
        plan = await self._own_plan(principal, plan_id)
        out = self._decorate(plan.result, principal, Action(plan.action), plan.state)
        out["state"] = plan.state
        out["approved"] = plan.state in ("approved", "consumed") and plan.approved_at is not None
        out["expires_at"] = format_utc(datetime.fromtimestamp(plan.expires_at, tz=UTC))
        if plan.state != "prepared":
            out.pop("approval_command", None)
        return out

    async def get_operation(self, principal: Principal, operation_id: str) -> dict[str, Any]:
        store = self._need_store()
        op = await store.get_operation(operation_id)
        if op is None or op.principal != principal.key:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such operation.")
        if op.state == "unknown" and op.action == Action.CREATE_PASS.value:
            op = await self.reconcile(op)
        return self._operation_view(op)

    @staticmethod
    def _operation_view(op: OperationRow) -> dict[str, Any]:
        status = "pending" if op.state == "executing" else op.state
        result = dict(op.result or {})
        result.pop("pre_pass_ids", None)
        return {
            "operation_id": op.id,
            "plan_id": op.plan_id,
            "action": op.action,
            "status": status,
            **result,
        }

    # -- execute -------------------------------------------------------------------------

    async def execute(
        self, principal: Principal, plan_id: str, idempotency_key: str
    ) -> dict[str, Any]:
        if not self._settings.enable_writes:  # the default deployment must answer this first
            raise ChannelsError(ErrorCode.WRITE_DISABLED, "Writes are disabled in this deployment.")
        store = self._need_store()
        plan = await self._own_plan(principal, plan_id)
        action = Action(plan.action)
        try:
            self._policy.check_execute(principal, action)
        except ChannelsError as exc:
            await self._audit("execute_denied", principal, plan_id=plan_id, code=exc.code.value)
            raise

        request_hash = _sha({"plan": plan.id, "body": plan.body_hash})
        existing = await store.find_operation(principal.key, idempotency_key)
        if existing is not None:
            if existing.request_hash != request_hash:
                raise ChannelsError(
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                    "This idempotency key was already used for a different plan.",
                )
            if existing.state == "unknown":
                existing = await self.reconcile(existing)
            return self._operation_view(existing)

        if action not in IMPLEMENTED_ACTIONS or plan.action != Action.CREATE_PASS.value:
            raise ChannelsError(ErrorCode.UNSUPPORTED_CAPABILITY, "Action is not implemented.")
        await self._registry.refresh()
        if not self._registry.is_verified(CAP_CREATE):
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                "create_pass has no local verification record for this DVR.",
                details={"capability": CAP_CREATE},
            )

        self._check_plan_state(plan)
        self._check_approval(plan, principal)

        # Fresh re-read immediately before dispatch: approval is void if the world changed.
        fresh, _, _ = await self._passes.fetch(fresh=True)
        body = plan.body
        series_id = body["EQ"]["SeriesID"]
        tags = [body["EQ"]["Tags"]] if "Tags" in body["EQ"] else []
        fingerprint = criteria_fingerprint(series_id, tags)
        if any(p.fingerprint == fingerprint and not p.has_unsupported_fields for p in fresh):
            await store.set_plan_state(plan.id, "expired", ("approved",))
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "An identical pass now exists; approval is void.",
                details={"reason": "duplicate_created"},
            )
        if (
            self._dup_hash(self._dup_scope(fresh, series_id)) != plan.dup_hash
            or self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash
        ):
            await store.set_plan_state(plan.id, "expired", ("approved",))
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "Passes or verification changed since approval; prepare a new plan.",
                details={"reason": "state_changed"},
            )

        pre_ids = sorted(p.id for p in fresh if p.id)
        pre_fp_count = sum(1 for p in fresh if p.fingerprint == fingerprint)
        operation_id = str(uuid.uuid4())
        outcome, op = await store.begin_execution(
            plan_id=plan.id,
            principal=principal.key,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operation_id=operation_id,
            action=plan.action,
            dvr_fingerprint=self._registry.fingerprint,
            initial_result={
                "pre_pass_ids": pre_ids,
                "pre_fingerprint_count": pre_fp_count,
                "fingerprint": fingerprint,
            },
        )
        if outcome == "replay" and op is not None:
            return self._operation_view(op)
        if outcome == "conflict":
            raise ChannelsError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "This idempotency key was already used for a different plan.",
            )
        if outcome == "blocked" and op is not None:
            raise ChannelsError(
                ErrorCode.OUTCOME_UNKNOWN,
                "An earlier write has an unresolved outcome and blocks further changes until it "
                "is reconciled.",
                retryable=False,
                details={"blocking_operation_id": op.id},
            )
        if outcome != "started" or op is None:
            raise ChannelsError(
                ErrorCode.APPROVAL_REQUIRED, "The plan is no longer approved for execution."
            )

        await self._audit(
            "execute_dispatching",
            principal,
            plan_id=plan.id,
            operation_id=op.id,
            action=plan.action,
        )
        log_event(_log, "execute_dispatch", action=plan.action, operation_id=op.id)
        return await self._dispatch_create(store, principal, plan, op, body, fingerprint)

    def _check_plan_state(self, plan: PlanRow) -> None:
        if plan.state == "prepared":
            raise ChannelsError(
                ErrorCode.APPROVAL_REQUIRED,
                "The operator has not approved this plan. Ask the operator to run the approve "
                "command shown in the plan.",
                details={
                    "approval_command": (
                        f"channels-dvr-mcp --config <same-config-as-server> approve {plan.id}"
                    )
                },
            )
        if plan.state in ("expired", "rejected", "consumed"):
            raise ChannelsError(
                ErrorCode.PLAN_EXPIRED,
                {
                    "expired": "The plan expired; prepare a new one.",
                    "rejected": "The operator rejected this plan.",
                    "consumed": "This plan was already executed.",
                }[plan.state],
                details={"state": plan.state},
            )

    def _check_approval(self, plan: PlanRow, principal: Principal) -> None:
        approval = plan.approval or {}
        valid = (
            plan.state == "approved"
            and approval.get("principal") == principal.key
            and approval.get("dvr_fingerprint") == self._registry.fingerprint
            and approval.get("body_hash") == plan.body_hash
            and approval.get("revision_hash") == plan.revision_hash
            and plan.dvr_fingerprint == self._registry.fingerprint
        )
        if not valid:
            raise ChannelsError(
                ErrorCode.APPROVAL_REQUIRED, "The recorded approval does not match this plan."
            )

    async def _dispatch_create(
        self,
        store: StateStore,
        principal: Principal,
        plan: PlanRow,
        op: OperationRow,
        body: dict[str, Any],
        fingerprint: str,
    ) -> dict[str, Any]:
        context = dict(op.result or {})
        grant = WriteGrant(plan.action, plan.id)
        state = "unknown"
        extra: dict[str, Any] = {}
        try:
            try:
                await self._private.create_rule(body, grant)
            except OutcomeUnknownError as exc:
                extra["message"] = exc.message
            except ChannelsError as exc:
                # Definite pre-send / rejection failures: create never applied.
                state = "failed"
                extra = {"error": {"code": exc.code.value, "message": exc.message}}
            else:
                # Create was dispatched; postcondition failures must stay unknown, never leave
                # the journal stuck in ``executing`` (that blocks all further writes).
                try:
                    found = await self._find_created(context)
                except ChannelsError as exc:
                    extra = {
                        "message": (
                            "Create was sent but the postcondition re-read failed; "
                            f"outcome unknown ({exc.code.value})."
                        )
                    }
                else:
                    if found is not None:
                        state = "succeeded"
                        extra = {
                            "resulting_pass": to_pass(found[0]).model_dump(mode="json"),
                            "evidence": {
                                "verified_by_reread": True,
                                "matching_new_passes": found[1],
                            },
                        }
                    else:
                        extra = {
                            "message": (
                                "The DVR accepted the request but the new pass was not found on "
                                "re-read; outcome unknown."
                            )
                        }
            self._passes.invalidate()
            result = {**context, **extra}
            await asyncio.shield(store.finish_operation(op.id, state, result))
        except asyncio.CancelledError:
            await asyncio.shield(
                store.finish_operation(
                    op.id,
                    "unknown",
                    {**context, "message": "cancelled after dispatch"},
                )
            )
            raise
        await self._audit(
            "execute_result", principal, operation_id=op.id, state=state, plan_id=plan.id
        )
        final = await store.get_operation(op.id)
        assert final is not None
        view = self._operation_view(final)
        if state == "unknown":
            view["warning"] = (
                "OUTCOME_UNKNOWN: do not resubmit. Use channels_get_operation to reconcile."
            )
        return view

    async def _find_created(self, context: dict[str, Any]) -> tuple[RawPass, int] | None:
        """Postcondition: a pass with the planned criteria that did not exist before dispatch."""
        fresh, _, _ = await self._passes.fetch(fresh=True)
        pre_ids = set(context.get("pre_pass_ids", []))
        fp = context.get("fingerprint")
        matching = [p for p in fresh if p.fingerprint == fp]
        with_ids = [p for p in matching if p.id is not None]
        if with_ids:
            new = [p for p in with_ids if p.id not in pre_ids]
            return (new[0], len(new)) if new else None
        # The DVR exposes no pass IDs: fall back to a count increase for this fingerprint.
        if len(matching) > int(context.get("pre_fingerprint_count", 0)):
            return matching[-1], len(matching) - int(context.get("pre_fingerprint_count", 0))
        return None

    async def reconcile(self, op: OperationRow) -> OperationRow:
        """Use safe reads to resolve an ``unknown`` create. Never resubmits; never marks failed."""
        store = self._need_store()
        context = dict(op.result or {})
        try:
            found = await self._find_created(context)
        except ChannelsError:
            return op
        if found is None:
            return op
        context["resulting_pass"] = to_pass(found[0]).model_dump(mode="json")
        context["evidence"] = {
            "verified_by_reread": True,
            "matching_new_passes": found[1],
            "reconciled": True,
        }
        await store.finish_operation(op.id, "succeeded", context)
        await store.audit("operation_reconciled", None, {"operation_id": op.id})
        refreshed = await store.get_operation(op.id)
        return refreshed or op

    async def resolve_manually(self, operation_id: str, outcome: str, operator: str) -> bool:
        """Operator attestation for an ``unknown`` operation (CLI only)."""
        from .approval import resolve_operation

        return await resolve_operation(self._need_store(), operation_id, outcome, operator)


__all__ = ["PLAN_TTL_SECONDS", "OperationsService", "create_body"]
