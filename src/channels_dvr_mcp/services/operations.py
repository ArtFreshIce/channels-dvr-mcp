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
    CAP_CANCEL,
    CAP_CREATE,
    CAP_DELETE,
    CAP_SCHEDULE,
    CAP_TRASH,
    CAP_UPDATE,
    IMPLEMENTED_ACTIONS,
    CapabilityRegistry,
    action_capability,
)
from ..api.client import WriteGrant
from ..api.private import PrivateApi, RawPass, fingerprint_from_rule_body
from ..config import Action, Settings
from ..errors import ChannelsError, ErrorCode, OutcomeUnknownError
from ..logging import LOGGER_NAME, log_event
from ..models.tools import (
    CancelJobInput,
    CreatePassInput,
    DeletePassInput,
    ScheduleAiringInput,
    TrashRecordingInput,
    UpdatePassInput,
)
from ..policy import Policy, Principal
from ..state.database import OperationRow, PlanRow, StateStore, canonical_json
from ..timeutil import format_utc, normalize_epoch
from .duplicates import DuplicateService
from .guide import GuideService
from .library import LibraryService
from .passes import PassService, to_pass
from .write_actions import (
    IMAGE_UPDATE_MESSAGE,
    apply_pass_patch,
    patch_non_image_fields,
    recreate_suggestion,
    schedule_job_body,
)

_log = logging.getLogger(LOGGER_NAME)

PLAN_TTL_SECONDS = 300
PREVIEW_SAMPLE = 10
PREVIEW_MAX_AIRINGS = 2000


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()[:32]


def _requested_retention(change: CreatePassInput) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if change.keep_num is not None:
        out["KeepNum"] = change.keep_num
    if change.keep_only is not None:
        out["KeepOnly"] = change.keep_only
    if change.limit is not None:
        out["Limit"] = change.limit
    if change.rerecord is not None:
        out["Rerecord"] = change.rerecord
    return out


def create_body(change: CreatePassInput) -> dict[str, Any]:
    """The only request body this server ever sends to /dvr/rules/new."""
    eq: dict[str, Any] = {}
    inn: dict[str, Any] = {}
    ne: dict[str, Any] = {}
    ni: dict[str, Any] = {}
    gt: dict[str, Any] = {}
    lt: dict[str, Any] = {}
    if change.match is not None:
        if change.match.eq:
            eq.update(change.match.eq)
        if change.match.in_:
            inn.update(change.match.in_)
        if change.match.ne:
            ne.update(change.match.ne)
        if change.match.ni:
            ni.update(change.match.ni)
        if change.match.gt:
            gt.update(change.match.gt)
        if change.match.lt:
            lt.update(change.match.lt)
    if change.series_id is not None:
        eq["SeriesID"] = change.series_id
        new_only = True if change.new_only is None else change.new_only
        if new_only:
            eq["Tags"] = "New"
    body: dict[str, Any] = {
        "Name": change.name,
        "EQ": eq,
        "PaddingStart": change.padding_start_seconds,
        "PaddingEnd": change.padding_end_seconds,
        "Paused": change.paused,
    }
    if inn:
        body["IN"] = inn
    if ne:
        body["NE"] = ne
    if ni:
        body["NI"] = ni
    if gt:
        body["GT"] = gt
    if lt:
        body["LT"] = lt
    if change.keep_num is not None:
        body["KeepNum"] = change.keep_num
    if change.keep_only is not None:
        body["KeepOnly"] = change.keep_only
    if change.limit is not None:
        body["Limit"] = change.limit
    if change.rerecord is not None:
        body["Rerecord"] = change.rerecord
    if change.priority is not None:
        body["Priority"] = change.priority
    if change.duplicates is not None:
        body["Duplicates"] = change.duplicates
    if change.image_url is not None:
        body["Image"] = change.image_url
    return body


def _criteria_diff(body: dict[str, Any]) -> dict[str, Any]:
    eq_raw = body.get("EQ")
    eq: dict[str, Any] = dict(eq_raw) if isinstance(eq_raw, dict) else {}
    tags_raw = eq.get("Tags")
    tags = [tags_raw] if isinstance(tags_raw, str) else list(tags_raw or [])
    series_raw = eq.get("SeriesID")
    series_id = series_raw if isinstance(series_raw, str) else None

    def _op(key: str) -> dict[str, Any]:
        raw = body.get(key)
        return dict(raw) if isinstance(raw, dict) else {}

    return {
        "series_id": series_id,
        "tags": tags,
        "eq": eq,
        "in": _op("IN"),
        "ne": _op("NE"),
        "ni": _op("NI"),
        "gt": _op("GT"),
        "lt": _op("LT"),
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
                "Recording changes need state_dir set to an absolute folder in the server config. "
                "Searching still works.",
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
    def _dup_scope(passes: list[RawPass], series_id: str | None) -> list[RawPass]:
        if series_id is None:
            return list(passes)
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
        if self._settings.private_api_profile is None:
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                'This change needs private_api_profile = "community-2026-12" in the server '
                "config. Searching recordings still works. Add the line, restart, then try again.",
                details={"capability": action.value},
            )
        await self._registry.refresh()
        if isinstance(change, CreatePassInput):
            return await self._prepare_create(store, principal, change)
        if isinstance(change, UpdatePassInput):
            return await self._prepare_update(store, principal, change)
        if isinstance(change, DeletePassInput):
            return await self._prepare_delete(store, principal, change)
        if isinstance(change, ScheduleAiringInput):
            return await self._prepare_schedule(store, principal, change)
        if isinstance(change, CancelJobInput):
            return await self._prepare_cancel(store, principal, change)
        if isinstance(change, TrashRecordingInput):
            return await self._prepare_trash(store, principal, change)
        raise ChannelsError(ErrorCode.UNSUPPORTED_CAPABILITY, "Unsupported action.")

    async def _prepare_create(
        self, store: StateStore, principal: Principal, change: CreatePassInput
    ) -> dict[str, Any]:
        body = create_body(change)
        fingerprint = fingerprint_from_rule_body(body)
        criteria = _criteria_diff(body)
        series_id = criteria["series_id"]
        requested_retention = _requested_retention(change)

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
        scope = self._dup_scope(passes, series_id)
        if series_id is not None:
            possible = [p for p in scope if p.series_id == series_id]
            unparseable = [p for p in scope if p.series_id is None]
        else:
            possible = []
            unparseable = [p for p in scope if p.has_unsupported_fields]
        dup_hash = self._dup_hash(scope)

        report = await self._duplicates.check(
            series_id=series_id, title=change.name, fresh_passes=passes
        )
        preview = await self._preview(body, change)
        blockers: list[str] = []
        if preview["mode"] != "server_rule_test":
            blockers.append("server_preview_unverified")
        if not self._registry.is_verified(CAP_CREATE):
            blockers.append("create_unverified")
        observed = self._registry.observed_defaults()
        retention: dict[str, Any]
        if requested_retention:
            retention = {
                "known": True,
                "source": "requested",
                "requested_settings": requested_retention,
                "observed_settings_on_verification_pass": observed,
                "note": "Retention fields listed in requested_settings will be sent on create.",
            }
        elif observed is None:
            blockers.append("retention_defaults_unknown")
            retention = {
                "known": False,
                "note": "The DVR's default keep settings are unknown. Ask the user how many "
                "episodes to keep (keep_num, and keep_only if they want only new episodes) "
                "and prepare again with those fields. Do not send them to a terminal.",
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
        if series_id is not None:
            known_effects = [
                f"Creates one series pass named {change.name!r} for SeriesID {series_id}."
            ]
        else:
            known_effects = [f"Creates one advanced pass named {change.name!r}."]
        if requested_retention:
            known_effects.append(f"Requested retention: {requested_retention}.")
        after: dict[str, Any] = {
            "name": change.name,
            "criteria": criteria,
            "paused": change.paused,
            "padding_start_seconds": change.padding_start_seconds,
            "padding_end_seconds": change.padding_end_seconds,
        }
        if requested_retention:
            after["retention"] = requested_retention
        if change.priority is not None:
            after["priority"] = change.priority
        if change.duplicates is not None:
            after["duplicates"] = change.duplicates
        result: dict[str, Any] = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {"series_id": series_id, "name": change.name, "criteria": criteria},
            "diff": {"before": None, "after": after},
            "affected_jobs": preview.pop("affected_jobs", []),
            "duplicate_findings": report.model_dump(mode="json"),
            "possible_duplicate_passes": [
                to_pass(p).model_dump(mode="json") for p in [*possible, *unparseable]
            ][:20],
            "preview": preview,
            "retention": retention,
            "known_effects": known_effects,
            "unknown_effects": unknown_effects,
            "risk": risk,
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.CREATE_PASS, "prepared")

    async def _persist_plan(
        self,
        store: StateStore,
        principal: Principal,
        action: str,
        plan_id: str,
        body: dict[str, Any],
        body_hash: str,
        result: dict[str, Any],
        revision: str,
        dup_hash: str,
        executable: bool,
        blockers: list[str],
        now: float,
    ) -> None:
        await store.create_plan(
            plan_id=plan_id,
            principal=principal.key,
            dvr_fingerprint=self._registry.fingerprint,
            action=action,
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
        await self._audit("plan_prepared", principal, plan_id=plan_id, action=action)

    def _cap_blockers(self, action: Action, capability: str) -> list[str]:
        blockers: list[str] = []
        if not self._registry.is_verified(capability):
            blockers.append(f"no local verification record for {capability}")
        return blockers

    @staticmethod
    def _explain_blockers(blockers: list[str]) -> list[str]:
        help_for = {
            "server_preview_unverified": (
                "Call channels_setup, then prepare this again. It does not record or delete anything."
            ),
            "create_unverified": "Call channels_setup, then prepare this again.",
            "retention_defaults_unknown": (
                "Ask how many episodes to keep, then prepare again with keep_num. Nothing was saved."
            ),
            "preview_failed": (
                "The guide preview did not answer. Prepare again in a moment. Nothing was saved."
            ),
            "airing_missing_program_id": (
                "This airing has no program id, so it cannot be scheduled. Pick a different airing."
            ),
            "recording_locked_or_unknown_lock": (
                "This recording is locked, or Channels did not say whether it is locked. It was left alone."
            ),
        }
        explained: list[str] = []
        for blocker in blockers:
            if blocker in help_for:
                explained.append(help_for[blocker])
            elif blocker.startswith("no local verification"):
                explained.append(
                    "Call channels_setup, then prepare this again. Nothing has been saved."
                )
            else:
                explained.append(
                    f"{blocker}. This plan was not saved to the DVR. Fix that and prepare again."
                )
        return explained

    async def _prepare_update(
        self, store: StateStore, principal: Principal, change: UpdatePassInput
    ) -> dict[str, Any]:
        if not change.patch.has_changes():
            raise ChannelsError(
                ErrorCode.INVALID_ARGUMENT, "update_pass patch must change a field."
            )
        from ..api.private import parse_pass

        try:
            resp = await self._private._client.request(
                "rules.get", path_params={"id": change.pass_id}
            )
        except ChannelsError as exc:
            if exc.code is ErrorCode.NOT_FOUND:
                raise ChannelsError(ErrorCode.NOT_FOUND, "No such pass.") from exc
            raise
        wire = resp.data if isinstance(resp.data, dict) else None
        raw = parse_pass(wire) if wire else None
        if raw is None or raw.id is None:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such pass.")
        if raw.revision_hash != change.expected_revision:
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "Pass revision changed; re-read the pass and prepare again.",
                details={"reason": "revision_mismatch"},
            )

        # Image cannot be changed via PUT on live Channels — explain and offer recreate.
        if change.patch.image_url is not None and not patch_non_image_fields(change.patch):
            suggestion = recreate_suggestion(
                existing=raw, raw=wire or {}, image_url=change.patch.image_url, patch=change.patch
            )
            # No plan_id (like already_exists): nothing to approve or execute.
            return {
                "plan_id": None,
                "status": "image_requires_recreate",
                "action": change.action,
                "executable": False,
                "approval_required": False,
                "execution_available": False,
                "execution_blockers": [],
                "blockers": ["image_requires_recreate"],
                "message": IMAGE_UPDATE_MESSAGE,
                "targets": {"pass_id": change.pass_id, "name": raw.name},
                "diff": {"before": to_pass(raw).model_dump(mode="json"), "after": None},
                "recreate_suggestion": suggestion,
                "known_effects": [
                    "No DVR write was planned. Use delete_pass then create_pass with image_url."
                ],
                "unknown_effects": [],
                "risk": "elevated",
                "preview": {"mode": "n/a"},
                "retention": {"known": True, "note": "Recreate can carry retention fields over."},
            }

        body = apply_pass_patch(raw, wire or {}, change.patch)
        body_for_plan = {**body, "pass_id": change.pass_id}
        blockers = self._cap_blockers(Action.UPDATE_PASS, CAP_UPDATE)
        now = self._clock()
        plan_id = str(uuid.uuid4())
        body_hash = _sha(body)
        dup_hash = _sha(raw.revision_hash)
        revision = self._plan_revision(body_hash, dup_hash)
        executable = not blockers
        known_effects = [f"Updates pass {change.pass_id!r}."]
        unknown_effects = ["Channels may reschedule jobs after criteria/retention changes."]
        image_note: dict[str, Any] | None = None
        if change.patch.image_url is not None:
            image_note = recreate_suggestion(
                existing=raw,
                raw=wire or {},
                image_url=change.patch.image_url,
                patch=change.patch,
            )
            known_effects.append(
                "patch.image_url was ignored for this PUT update (Channels does not persist Image "
                "on update). See recreate_suggestion to change artwork."
            )
        result = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {"pass_id": change.pass_id, "name": body.get("Name")},
            "diff": {
                "before": to_pass(raw).model_dump(mode="json"),
                "after": body,
            },
            "preview": {"mode": "n/a"},
            "retention": {"known": True, "source": "patch"},
            "known_effects": known_effects,
            "unknown_effects": unknown_effects,
            "risk": "elevated",
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        if image_note is not None:
            result["recreate_suggestion"] = image_note
            result["warnings"] = ["IMAGE_IGNORED_USE_RECREATE"]
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body_for_plan,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.UPDATE_PASS, "prepared")

    async def _prepare_delete(
        self, store: StateStore, principal: Principal, change: DeletePassInput
    ) -> dict[str, Any]:
        passes, _, _ = await self._passes.fetch(fresh=True)
        raw = next((p for p in passes if p.id == change.pass_id), None)
        if raw is None:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such pass.")
        if raw.revision_hash != change.expected_revision:
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "Pass revision changed; re-read the pass and prepare again.",
                details={"reason": "revision_mismatch"},
            )
        body = {"pass_id": change.pass_id, "expected_revision": change.expected_revision}
        blockers = self._cap_blockers(Action.DELETE_PASS, CAP_DELETE)
        now = self._clock()
        plan_id = str(uuid.uuid4())
        body_hash = _sha(body)
        dup_hash = _sha(raw.revision_hash)
        revision = self._plan_revision(body_hash, dup_hash)
        executable = not blockers
        result = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {"pass_id": change.pass_id, "name": raw.name},
            "diff": {"before": to_pass(raw).model_dump(mode="json"), "after": None},
            "preview": {"mode": "n/a"},
            "retention": {"known": True, "note": "Deleting a pass may cancel future jobs."},
            "known_effects": [
                f"Deletes pass {change.pass_id!r} ({raw.name!r}).",
                "Future recordings scheduled by this pass may be cancelled.",
            ],
            "unknown_effects": ["Existing recordings are not deleted by pass deletion."],
            "risk": "elevated",
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.DELETE_PASS, "prepared")

    async def _prepare_schedule(
        self, store: StateStore, principal: Principal, change: ScheduleAiringInput
    ) -> dict[str, Any]:
        channel, wire, airing = await self._guide.resolve_airing_ref(change.airing_ref)
        if channel is None or wire.Time is None or wire.Duration is None:
            raise ChannelsError(
                ErrorCode.NOT_FOUND,
                "airing_ref could not be resolved in the next 7 days of guide data.",
            )
        time_epoch, duration = int(wire.Time), int(wire.Duration)
        body = schedule_job_body(
            title=airing.title,
            channel=channel,
            time_epoch=time_epoch,
            duration=duration,
            program_id=airing.program_id,
            series_id=airing.series_id,
            episode_title=airing.episode_title,
            summary=airing.summary,
        )
        body_for_plan = {**body, "airing_ref": change.airing_ref}
        blockers = self._cap_blockers(Action.SCHEDULE_AIRING, CAP_SCHEDULE)
        if not airing.program_id:
            blockers.append("airing_missing_program_id")
        now = self._clock()
        plan_id = str(uuid.uuid4())
        body_hash = _sha(body)
        dup_hash = _sha(change.airing_ref)
        revision = self._plan_revision(body_hash, dup_hash)
        executable = not blockers
        result = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {
                "airing_ref": change.airing_ref,
                "title": airing.title,
                "channel": channel,
                "start_at": airing.start_at,
            },
            "diff": {"before": None, "after": body},
            "preview": {
                "mode": "resolved_airing",
                "samples": [
                    {
                        "title": airing.title,
                        "episode_title": airing.episode_title,
                        "start_at": airing.start_at,
                        "channel": channel,
                        "program_id": airing.program_id,
                    }
                ],
            },
            "retention": {"known": True, "note": "One-shot jobs do not set pass retention."},
            "known_effects": [f"Schedules one recording of {airing.title!r} on channel {channel}."],
            "unknown_effects": ["Tuner conflicts may cause the job to be skipped."],
            "risk": "elevated",
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body_for_plan,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.SCHEDULE_AIRING, "prepared")

    async def _prepare_cancel(
        self, store: StateStore, principal: Principal, change: CancelJobInput
    ) -> dict[str, Any]:
        jobs, _ = await self._library.all_jobs()
        job = next((j for j in jobs if j.id == change.job_id), None)
        if job is None:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such job.")
        if job.revision_hash != change.expected_revision:
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "Job revision changed; re-read jobs and prepare again.",
                details={"reason": "revision_mismatch"},
            )
        body = {"job_id": change.job_id, "expected_revision": change.expected_revision}
        blockers = self._cap_blockers(Action.CANCEL_JOB, CAP_CANCEL)
        now = self._clock()
        plan_id = str(uuid.uuid4())
        body_hash = _sha(body)
        dup_hash = _sha(job.revision_hash)
        revision = self._plan_revision(body_hash, dup_hash)
        executable = not blockers
        result = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {"job_id": change.job_id, "name": job.name, "start_at": job.start_at},
            "diff": {"before": job.model_dump(mode="json"), "after": None},
            "preview": {"mode": "n/a"},
            "retention": {"known": True},
            "known_effects": [f"Cancels job {change.job_id!r}."],
            "unknown_effects": [
                "If recording has already started, cancellation may stop capture mid-stream."
            ],
            "risk": "elevated",
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.CANCEL_JOB, "prepared")

    async def _prepare_trash(
        self, store: StateStore, principal: Principal, change: TrashRecordingInput
    ) -> dict[str, Any]:
        recording, _warnings = await self._library.get_recording(change.kind, change.recording_id)
        if recording.revision_hash != change.expected_revision:
            raise ChannelsError(
                ErrorCode.STALE_PLAN,
                "Recording revision changed; re-read and prepare again.",
                details={"reason": "revision_mismatch"},
            )
        blockers = self._cap_blockers(Action.TRASH_RECORDING, CAP_TRASH)
        if recording.locked is not False:  # True or None (unknown) → refuse
            blockers.append("recording_locked_or_unknown_lock")
        body = {
            "kind": change.kind,
            "recording_id": change.recording_id,
            "expected_revision": change.expected_revision,
            "pass_id": None,
        }
        now = self._clock()
        plan_id = str(uuid.uuid4())
        body_hash = _sha(body)
        dup_hash = _sha(recording.revision_hash)
        revision = self._plan_revision(body_hash, dup_hash)
        executable = not blockers
        result = {
            "plan_id": plan_id,
            "status": "prepared",
            "action": change.action,
            "normalized_action": body,
            "targets": {
                "kind": change.kind,
                "recording_id": change.recording_id,
                "title": recording.title,
            },
            "diff": {"before": recording.model_dump(mode="json"), "after": None},
            "preview": {"mode": "n/a"},
            "retention": {
                "known": True,
                "note": "DELETE /dvr/files/{id} moves the recording to Channels Trash (not permanent).",
            },
            "known_effects": [
                f"Trashes {change.kind} recording {change.recording_id!r} ({recording.title!r})."
            ],
            "unknown_effects": ["Trash retention days are controlled by Channels DVR settings."],
            "risk": "elevated",
            "expires_at": format_utc(datetime.fromtimestamp(now + PLAN_TTL_SECONDS, tz=UTC)),
            "revision_hash": revision,
            "approval_required": True,
            "executable": executable,
            "blockers": blockers,
        }
        await self._persist_plan(
            store,
            principal,
            change.action,
            plan_id,
            body,
            body_hash,
            result,
            revision,
            dup_hash,
            executable,
            blockers,
            now,
        )
        return self._decorate(result, principal, Action.TRASH_RECORDING, "prepared")

    def _decorate(
        self, result: dict[str, Any], principal: Principal, action: Action, state: str
    ) -> dict[str, Any]:
        out = dict(result)
        out["state"] = state
        exec_blockers = self._execution_status(principal, action)
        out["execution_available"] = bool(result.get("executable")) and not exec_blockers
        out["execution_blockers"] = exec_blockers
        what_to_do = self._explain_blockers(list(result.get("blockers") or []))
        for item in exec_blockers:
            message = item.get("message")
            if isinstance(message, str) and message not in what_to_do:
                what_to_do.append(message)
        if what_to_do:
            out["what_to_do"] = what_to_do
        out["approval_required"] = bool(self._settings.require_cli_approval)
        if result.get("plan_id") and state == "prepared" and self._settings.require_cli_approval:
            # Same --config / CHANNELS_* as the server is required so state_dir matches.
            out["approval_command"] = (
                f"channels-dvr-mcp --config <same-config-as-server> approve {result['plan_id']}"
            )
            out["approval_hint"] = (
                "Run approve with the same configuration file or CHANNELS_* environment the "
                "MCP server uses (especially state_dir and dvr_url)."
            )
        elif result.get("plan_id") and state == "prepared":
            out.pop("approval_command", None)
            out["approval_hint"] = (
                "CLI approval is disabled (require_cli_approval=false). After the operator "
                "confirms the plan details in chat, call channels_execute_change."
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
            series_id = change.series_id or (
                body["EQ"].get("SeriesID") if isinstance(body.get("EQ"), dict) else None
            )
            if not isinstance(series_id, str) or not series_id:
                notes.append(
                    "local_estimate unavailable without SeriesID; server rule-test preview is "
                    "required for advanced (non-series) passes."
                )
            else:
                try:
                    now = datetime.now(UTC).replace(microsecond=0)
                    pairs, meta = await self._guide.fetch_window(
                        now, now + timedelta(days=7), fresh=True
                    )
                    new_only = (
                        True
                        if change.series_id is not None and change.new_only is None
                        else bool(change.new_only)
                    )
                    airings = [
                        (w, c.Number or c.ChannelID)
                        for c, w in pairs
                        if w.SeriesID == series_id and (not new_only or "New" in w.Tags)
                    ]
                    mode = "local_estimate"
                    complete = meta.complete
                    coverage_start, coverage_end = meta.coverage_start, meta.coverage_end
                    notes.append(
                        "local_estimate: derived from the next 7 days of guide data; it cannot "
                        "satisfy the create-pass execution gate."
                    )
                except ChannelsError as exc:
                    failed = True
                    notes.append(f"guide estimate unavailable: {exc.code.value}")

        from ..models.wire import GuideAiringWire  # local import keeps the module header small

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
        if op.state == "unknown":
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
            raise ChannelsError(
                ErrorCode.WRITE_DISABLED,
                "Recording changes are off. Set enable_writes = true in config.local.toml, "
                "list the actions in allowed_actions, then quit the app and open it again. "
                "Searching still works.",
            )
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

        if action not in IMPLEMENTED_ACTIONS:
            raise ChannelsError(ErrorCode.UNSUPPORTED_CAPABILITY, "Action is not implemented.")
        await self._registry.refresh()
        capability = action_capability(action)
        if not self._registry.is_verified(capability):
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                f"Call channels_setup before {action.value}. It does not record or delete "
                "anything. Then prepare a new plan.",
                details={"capability": capability},
            )

        plan = await self._ensure_approved_for_execute(store, plan, principal)

        initial_result = await self._preflight_for_execute(store, plan, action)
        operation_id = str(uuid.uuid4())
        outcome, op = await store.begin_execution(
            plan_id=plan.id,
            principal=principal.key,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            operation_id=operation_id,
            action=plan.action,
            dvr_fingerprint=self._registry.fingerprint,
            initial_result=initial_result,
        )
        if outcome == "replay" and op is not None:
            return self._operation_view(op)
        if outcome == "conflict":
            raise ChannelsError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "This idempotency key was already used for a different plan.",
            )
        if outcome == "blocked" and op is not None:
            op = await self.reconcile(op)
            if op.state != "unknown":
                outcome, op = await store.begin_execution(
                    plan_id=plan.id,
                    principal=principal.key,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    operation_id=operation_id,
                    action=plan.action,
                    dvr_fingerprint=self._registry.fingerprint,
                    initial_result=initial_result,
                )
            if outcome == "replay" and op is not None:
                return self._operation_view(op)
            if outcome == "blocked" and op is not None:
                raise ChannelsError(
                    ErrorCode.OUTCOME_UNKNOWN,
                    "An earlier save could not be checked because Channels could not be re-read. "
                    "Try this change again in a moment. It will be checked then and was not sent "
                    "again. The server is not stuck, and no terminal command is needed.",
                    retryable=True,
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
        return await self._dispatch(store, principal, plan, op, action)

    async def _ensure_approved_for_execute(
        self, store: StateStore, plan: PlanRow, principal: Principal
    ) -> PlanRow:
        """Require CLI approval, or stamp a local trusted approval when configured."""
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
        if plan.state == "prepared":
            if self._settings.require_cli_approval:
                raise ChannelsError(
                    ErrorCode.APPROVAL_REQUIRED,
                    "This plan is ready and has not been approved. Run the approval_command from "
                    "the plan, then ask me to apply it. To confirm in chat instead, set "
                    "require_cli_approval = false in config.local.toml and restart the server.",
                    details={
                        "approval_command": (
                            f"channels-dvr-mcp --config <same-config-as-server> approve {plan.id}"
                        )
                    },
                )
            if not plan.executable:
                raise ChannelsError(
                    ErrorCode.UNSUPPORTED_CAPABILITY,
                    "The plan is not executable: " + ", ".join(plan.blockers),
                    details={"blockers": plan.blockers},
                )
            approver = f"trusted-stdio:{principal.key}"
            approval = {
                "principal": principal.key,
                "dvr_fingerprint": self._registry.fingerprint,
                "action": plan.action,
                "body_hash": plan.body_hash,
                "revision_hash": plan.revision_hash,
                "approver": approver,
                "approved_at": format_utc(datetime.now(UTC)),
                "mode": "require_cli_approval=false",
            }
            if not await store.approve_plan(plan.id, approver, approval):
                raise ChannelsError(
                    ErrorCode.PLAN_EXPIRED, "The plan changed or expired before execution."
                )
            refreshed = await store.get_plan(plan.id)
            if refreshed is None:
                raise ChannelsError(ErrorCode.NOT_FOUND, "No such plan.")
            plan = refreshed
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
        return plan

    def _invalidate_after(self, action: Action) -> None:
        if action in (Action.CREATE_PASS, Action.UPDATE_PASS, Action.DELETE_PASS):
            self._passes.invalidate()
        if action in (Action.SCHEDULE_AIRING, Action.CANCEL_JOB, Action.TRASH_RECORDING):
            self._library.invalidate()

    async def _expire_stale(
        self, store: StateStore, plan: PlanRow, message: str, reason: str
    ) -> None:
        await store.set_plan_state(plan.id, "expired", ("approved",))
        raise ChannelsError(ErrorCode.STALE_PLAN, message, details={"reason": reason})

    async def _preflight_for_execute(
        self, store: StateStore, plan: PlanRow, action: Action
    ) -> dict[str, Any]:
        """Fresh re-read immediately before dispatch: approval is void if the world changed."""
        body = plan.body
        if action is Action.CREATE_PASS:
            fresh, _, _ = await self._passes.fetch(fresh=True)
            eq_raw = body.get("EQ")
            eq: dict[str, Any] = dict(eq_raw) if isinstance(eq_raw, dict) else {}
            series_raw = eq.get("SeriesID")
            series_id = series_raw if isinstance(series_raw, str) else None
            fingerprint = fingerprint_from_rule_body(body)
            if any(p.fingerprint == fingerprint and not p.has_unsupported_fields for p in fresh):
                await self._expire_stale(
                    store,
                    plan,
                    "An identical pass now exists; approval is void.",
                    "duplicate_created",
                )
            if (
                self._dup_hash(self._dup_scope(fresh, series_id)) != plan.dup_hash
                or self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash
            ):
                await self._expire_stale(
                    store,
                    plan,
                    "Passes or verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {
                "pre_pass_ids": sorted(p.id for p in fresh if p.id),
                "pre_fingerprint_count": sum(1 for p in fresh if p.fingerprint == fingerprint),
                "fingerprint": fingerprint,
            }

        if action is Action.UPDATE_PASS:
            pass_id = str(body.get("pass_id") or "")
            try:
                raw = await self._private.get_rule(pass_id)
            except ChannelsError as exc:
                if exc.code is ErrorCode.NOT_FOUND:
                    await self._expire_stale(store, plan, "Pass no longer exists.", "missing")
                raise
            if raw is None or raw.id is None:
                await self._expire_stale(store, plan, "Pass no longer exists.", "missing")
            assert raw is not None
            if _sha(raw.revision_hash) != plan.dup_hash:
                await self._expire_stale(
                    store, plan, "Pass revision changed; prepare a new plan.", "revision_mismatch"
                )
            if self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash:
                await self._expire_stale(
                    store,
                    plan,
                    "Verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {"pass_id": pass_id, "pre_revision": raw.revision_hash}

        if action is Action.DELETE_PASS:
            pass_id = str(body.get("pass_id") or "")
            passes, _, _ = await self._passes.fetch(fresh=True)
            raw = next((p for p in passes if p.id == pass_id), None)
            if raw is None:
                await self._expire_stale(store, plan, "Pass no longer exists.", "missing")
            assert raw is not None
            if raw.revision_hash != body.get("expected_revision"):
                await self._expire_stale(
                    store, plan, "Pass revision changed; prepare a new plan.", "revision_mismatch"
                )
            if self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash:
                await self._expire_stale(
                    store,
                    plan,
                    "Verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {"pass_id": pass_id, "pre_revision": raw.revision_hash}

        if action is Action.SCHEDULE_AIRING:
            airing_ref = str(body.get("airing_ref") or "")
            channel, wire, airing = await self._guide.resolve_airing_ref(airing_ref)
            if channel is None or wire.Time is None:
                await self._expire_stale(
                    store,
                    plan,
                    "airing_ref could not be resolved; prepare a new plan.",
                    "airing_missing",
                )
            if _sha(airing_ref) != plan.dup_hash:
                await self._expire_stale(
                    store, plan, "Plan airing_ref mismatch; prepare a new plan.", "state_changed"
                )
            if self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash:
                await self._expire_stale(
                    store,
                    plan,
                    "Verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {
                "airing_ref": airing_ref,
                "program_id": airing.program_id,
                "start_at": airing.start_at,
                "channel": channel,
            }

        if action is Action.CANCEL_JOB:
            job_id = str(body.get("job_id") or "")
            jobs, _ = await self._library.all_jobs()
            job = next((j for j in jobs if j.id == job_id), None)
            if job is None:
                await self._expire_stale(store, plan, "Job no longer exists.", "missing")
            assert job is not None
            if job.revision_hash != body.get("expected_revision"):
                await self._expire_stale(
                    store, plan, "Job revision changed; prepare a new plan.", "revision_mismatch"
                )
            if self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash:
                await self._expire_stale(
                    store,
                    plan,
                    "Verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {"job_id": job_id, "pre_revision": job.revision_hash}

        if action is Action.TRASH_RECORDING:
            kind = str(body.get("kind") or "")
            recording_id = str(body.get("recording_id") or "")
            recording, _ = await self._library.get_recording(kind, recording_id)
            if recording.revision_hash != body.get("expected_revision"):
                await self._expire_stale(
                    store,
                    plan,
                    "Recording revision changed; prepare a new plan.",
                    "revision_mismatch",
                )
            if recording.locked is not False:
                await self._expire_stale(
                    store,
                    plan,
                    "Recording is locked or lock state is unknown; refuse trash.",
                    "locked",
                )
            if self._plan_revision(plan.body_hash, plan.dup_hash) != plan.revision_hash:
                await self._expire_stale(
                    store,
                    plan,
                    "Verification changed since approval; prepare a new plan.",
                    "state_changed",
                )
            return {
                "kind": kind,
                "recording_id": recording_id,
                "pre_revision": recording.revision_hash,
            }

        raise ChannelsError(ErrorCode.UNSUPPORTED_CAPABILITY, "Action is not implemented.")

    async def _dispatch(
        self,
        store: StateStore,
        principal: Principal,
        plan: PlanRow,
        op: OperationRow,
        action: Action,
    ) -> dict[str, Any]:
        context = dict(op.result or {})
        grant = WriteGrant(plan.action, plan.id)
        state = "unknown"
        extra: dict[str, Any] = {}
        try:
            try:
                if action is Action.CREATE_PASS:
                    body = {k: v for k, v in plan.body.items() if k != "pass_id"}
                    await self._private.create_rule(body, grant)
                elif action is Action.UPDATE_PASS:
                    pass_id = str(plan.body.get("pass_id") or "")
                    body = {k: v for k, v in plan.body.items() if k != "pass_id"}
                    await self._private.update_rule(pass_id, body, grant)
                elif action is Action.DELETE_PASS:
                    await self._private.delete_rule(str(plan.body.get("pass_id") or ""), grant)
                elif action is Action.SCHEDULE_AIRING:
                    body = {k: v for k, v in plan.body.items() if k != "airing_ref"}
                    await self._private.create_job(body, grant)
                elif action is Action.CANCEL_JOB:
                    await self._private.delete_job(str(plan.body.get("job_id") or ""), grant)
                elif action is Action.TRASH_RECORDING:
                    await self._private.delete_file(str(plan.body.get("recording_id") or ""), grant)
                else:
                    raise ChannelsError(
                        ErrorCode.UNSUPPORTED_CAPABILITY, "Action is not implemented."
                    )
            except OutcomeUnknownError as exc:
                self._invalidate_after(action)
                extra["message"] = exc.message
            except ChannelsError as exc:
                state = "failed"
                extra = {"error": {"code": exc.code.value, "message": exc.message}}
            else:
                self._invalidate_after(action)
                try:
                    post = await self._postcondition(action, plan, context)
                except ChannelsError:
                    extra = {
                        "message": (
                            "The change was sent once. A follow-up read of Channels failed, so it "
                            "is not confirmed yet. Call channels_get_operation. Do not send it again."
                        )
                    }
                else:
                    if post is None:
                        extra = {
                            "message": (
                                "The change was sent once, but a follow-up read did not show it "
                                "yet. Call channels_get_operation before treating it as failed. "
                                "Do not send it again."
                            )
                        }
                    else:
                        state = "succeeded"
                        extra = post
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
                "OUTCOME_UNKNOWN: the change was sent once and is not confirmed. Call "
                "channels_get_operation. Do not send it again. That check confirms it or clears "
                "it so a later change can proceed."
            )
        return view

    async def _postcondition(
        self, action: Action, plan: PlanRow, context: dict[str, Any]
    ) -> dict[str, Any] | None:
        if action is Action.CREATE_PASS:
            found = await self._find_created(context)
            if found is None:
                return None
            return {
                "resulting_pass": to_pass(found[0]).model_dump(mode="json"),
                "evidence": {"verified_by_reread": True, "matching_new_passes": found[1]},
            }

        if action is Action.UPDATE_PASS:
            pass_id = str(context.get("pass_id") or plan.body.get("pass_id") or "")
            try:
                raw = await self._private.get_rule(pass_id)
            except ChannelsError as exc:
                if exc.code is ErrorCode.NOT_FOUND:
                    return None
                raise
            if raw is None:
                return None
            if raw.revision_hash == context.get("pre_revision"):
                return None
            return {
                "resulting_pass": to_pass(raw).model_dump(mode="json"),
                "evidence": {"verified_by_reread": True},
            }

        if action is Action.DELETE_PASS:
            pass_id = str(context.get("pass_id") or plan.body.get("pass_id") or "")
            passes, _, _ = await self._passes.fetch(fresh=True)
            if any(p.id == pass_id for p in passes):
                return None
            return {"evidence": {"verified_by_reread": True, "pass_absent": True}}

        if action is Action.SCHEDULE_AIRING:
            program_id = context.get("program_id")
            jobs, _ = await self._library.all_jobs()
            match = next(
                (
                    j
                    for j in jobs
                    if program_id
                    and j.program_id == program_id
                    and j.start_at == context.get("start_at")
                ),
                None,
            )
            if match is None and program_id:
                match = next((j for j in jobs if j.program_id == program_id), None)
            if match is None:
                return None
            return {
                "resulting_job": match.model_dump(mode="json"),
                "evidence": {"verified_by_reread": True},
            }

        if action is Action.CANCEL_JOB:
            job_id = str(context.get("job_id") or plan.body.get("job_id") or "")
            jobs, _ = await self._library.all_jobs()
            job = next((j for j in jobs if j.id == job_id), None)
            if job is not None and not job.skipped:
                return None
            return {
                "evidence": {
                    "verified_by_reread": True,
                    "job_absent": job is None,
                    "job_skipped": bool(job and job.skipped),
                }
            }

        if action is Action.TRASH_RECORDING:
            kind = str(context.get("kind") or plan.body.get("kind") or "")
            recording_id = str(context.get("recording_id") or plan.body.get("recording_id") or "")
            try:
                await self._library.get_recording(kind, recording_id)
            except ChannelsError as exc:
                if exc.code is ErrorCode.NOT_FOUND:
                    return {"evidence": {"verified_by_reread": True, "recording_absent": True}}
                raise
            return None

        return None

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
        """Re-read the DVR and close an ``unknown`` operation. Never resubmits the write.

        A re-read that shows the change marks it succeeded. A re-read that shows it did not
        apply marks it failed so later changes are not stuck behind a terminal command.
        A re-read that cannot reach the DVR leaves the operation unknown.
        """
        if op.state != "unknown":
            return op
        store = self._need_store()
        plan = await store.get_plan(op.plan_id)
        if plan is None:
            context = dict(op.result or {})
            context["message"] = (
                "The saved plan for this change is gone, so it was not sent again. Look at "
                "Channels to see whether it applied. Later changes can proceed."
            )
            context["evidence"] = {
                "verified_by_reread": False,
                "reconciled": True,
                "applied": False,
                "plan_missing": True,
            }
            await store.finish_operation(op.id, "failed", context)
            await store.audit(
                "operation_reconciled", None, {"operation_id": op.id, "state": "failed"}
            )
            refreshed = await store.get_operation(op.id)
            return refreshed or op
        context = dict(op.result or {})
        try:
            post = await self._postcondition(Action(op.action), plan, context)
        except ChannelsError:
            return op
        if post is None:
            context["message"] = (
                "A later read did not show this change on the DVR. It was not sent again."
            )
            context["evidence"] = {
                "verified_by_reread": True,
                "reconciled": True,
                "applied": False,
            }
            state = "failed"
        else:
            context.update(post)
            evidence = dict(post.get("evidence") or {})
            evidence["reconciled"] = True
            context["evidence"] = evidence
            state = "succeeded"
        await store.finish_operation(op.id, state, context)
        await store.audit("operation_reconciled", None, {"operation_id": op.id, "state": state})
        refreshed = await store.get_operation(op.id)
        return refreshed or op

    async def resolve_manually(self, operation_id: str, outcome: str, operator: str) -> bool:
        """Operator attestation for an ``unknown`` operation (CLI only)."""
        from .approval import resolve_operation

        return await resolve_operation(self._need_store(), operation_id, outcome, operator)


__all__ = ["PLAN_TTL_SECONDS", "OperationsService", "create_body"]
