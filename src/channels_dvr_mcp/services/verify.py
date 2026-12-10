"""Verification harness (DESIGN.md section 11.1).

``channels_setup`` runs the safe reads and the rule-test non-mutation check from chat
and records the result. The CLI ``verify --exercise-create`` path remains for operators
who want a disposable pass so the server can observe retention defaults. That path never
deletes the pass it creates.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ..api.capabilities import (
    ADAPTER_VERSION,
    CAP_CANCEL,
    CAP_CREATE,
    CAP_DELETE,
    CAP_PREVIEW,
    CAP_SCHEDULE,
    CAP_TRASH,
    CAP_UPDATE,
)
from ..api.client import DvrClient, WriteGrant
from ..api.private import PrivateApi, fingerprint_from_rule_body, sanitize_observed_defaults
from ..api.public import PublicApi
from ..config import Settings
from ..errors import ChannelsError, ErrorCode
from ..state.database import StateStore, canonical_json


@dataclass
class VerificationReport:
    lines: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    observed_defaults: dict[str, Any] = field(default_factory=dict)
    disposable_pass_name: str | None = None
    ok: bool = True

    def say(self, text: str) -> None:
        self.lines.append(text)

    def fail(self, text: str) -> None:
        self.ok = False
        self.lines.append("FAIL  " + text)


async def _state_snapshot(public: PublicApi, private: PrivateApi) -> str:
    passes, _, _ = await private.list_rules()
    jobs = await public.list_jobs()
    return canonical_json(
        {
            "passes": sorted((p.id or "", p.revision_hash) for p in passes),
            "jobs": sorted(j.model_dump_json() for j in jobs.items),
        }
    )


_WRITE_CAPABILITIES = [
    CAP_CREATE,
    CAP_UPDATE,
    CAP_DELETE,
    CAP_SCHEDULE,
    CAP_CANCEL,
    CAP_TRASH,
]


async def discover_series_id(private: PrivateApi) -> str | None:
    """Pick a guide SeriesID for the non-mutation check. Titles are never returned.

    The first window is short. A failure there is reported immediately so a down DVR does not
    cost three long waits. A later window is tried only when the earlier one answered and was empty.
    """
    now = int(datetime.now(UTC).timestamp())
    for hours in (6, 24, 48):
        chunks, _ = await private.get_guide(now, hours * 3600, deadline_s=20.0)
        for chunk in chunks:
            for airing in chunk.airings:
                series_id = airing.SeriesID
                if isinstance(series_id, str) and series_id.strip():
                    return series_id.strip()
    return None


async def run_verification(
    *,
    settings: Settings,
    client: DvrClient,
    store: StateStore,
    fingerprint: str,
    series_id: str,
    exercise_create: bool,
    operator: str,
    build: str | None,
    confirm: Callable[[str], str] | None = None,
    grant_writes: bool = False,
) -> VerificationReport:
    """Execute the checks and, if all required checks pass, persist a verification record.

    ``client`` must be built with preview enabled; for ``exercise_create`` the settings must
    have writes enabled (the CLI derives such a copy; the long-running server never does).
    """
    report = VerificationReport()
    profile = settings.private_api_profile
    if profile is None:
        raise ChannelsError(
            ErrorCode.UNSUPPORTED_CAPABILITY, "Set private_api_profile before verifying."
        )
    public, private = PublicApi(client), PrivateApi(client)

    # 1. Safe read shape checks ----------------------------------------------------------
    try:
        passes, skipped, _ = await private.list_rules()
        report.say(f"ok    GET /dvr/rules parsed {len(passes)} pass(es), {skipped} skipped")
        if any(p.id is None for p in passes):
            report.say("note  some passes expose no ID field; update/delete could never be safe")
        now = datetime.now(UTC).replace(microsecond=0)
        chunks, _ = await private.get_guide(int(now.timestamp()), 3600)
        report.say(f"ok    guide returned {len(chunks)} channel group(s) for the next hour")
        jobs = await public.list_jobs()
        report.say(f"ok    GET /api/v1/jobs parsed {len(jobs.items)} job(s)")
        report.capabilities += ["passes_read", "guide", "duplicate_history"]
    except ChannelsError as exc:
        report.fail(f"safe read failed: {exc.code.value}")
        return report

    # 2. Rule-test non-mutation ------------------------------------------------------------
    body = {
        "Name": "channels-dvr-mcp verification (preview)",
        "EQ": {"SeriesID": series_id, "Tags": "New"},
        "PaddingStart": 0,
        "PaddingEnd": 0,
    }
    try:
        before = await _state_snapshot(public, private)
        airings = await private.rule_test(body)
        after = await _state_snapshot(public, private)
    except ChannelsError as exc:
        report.fail(f"rule test failed: {exc.code.value}")
        return report
    if before != after:
        report.fail("POST /dvr/rules/test CHANGED passes or jobs: preview is NOT side-effect free")
        return report
    report.say(f"ok    rule test returned {len(airings)} airing(s); passes and jobs unchanged")
    report.capabilities.append(CAP_PREVIEW)
    if grant_writes and not exercise_create:
        report.capabilities += list(_WRITE_CAPABILITIES)
        report.say(
            "note  write capabilities granted without a disposable pass; "
            "retention defaults were not captured"
        )

    # 3. Optional disposable create --------------------------------------------------------
    if exercise_create:
        host = client.target.host_header
        phrase = f"CREATE DISPOSABLE PASS ON {host}"
        answer = (
            confirm(
                f"This will create ONE disposable pass on {host} (it will not be deleted by this tool).\n"
                f"Only continue on a designated test DVR. Type {phrase!r}: "
            )
            if confirm
            else ""
        )
        if answer.strip() != phrase:
            report.fail("create exercise not confirmed; skipping")
            return report
        name = f"channels-dvr-mcp verification {uuid.uuid4().hex[:8]}"
        create_body = {
            "Name": name,
            "EQ": {"SeriesID": series_id, "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
            "Paused": False,
        }
        pre_ids = {p.id for p in passes if p.id}
        fp = fingerprint_from_rule_body(create_body)
        pre_count = sum(1 for p in passes if p.fingerprint == fp)
        try:
            await private.create_rule(create_body, WriteGrant("create_pass", "verify"))
            fresh, _, _ = await private.list_rules()
        except ChannelsError as exc:
            report.fail(f"create failed or outcome unknown: {exc.code.value}")
            return report
        created = [
            p
            for p in fresh
            if p.fingerprint == fp and (p.id not in pre_ids if p.id else True) and p.name == name
        ]
        if not created or (
            not any(p.id for p in created)
            and len([p for p in fresh if p.fingerprint == fp]) <= pre_count
        ):
            report.fail("the created pass was not found on re-read with matching criteria")
            return report
        report.say(f"ok    created pass {name!r} and verified its criteria on re-read")
        report.say(
            "ACTION remove that disposable pass in the Channels UI (this tool never deletes)"
        )
        observed_raw = {**created[0].unsupported_values, **created[0].retention_wire()}
        report.observed_defaults = sanitize_observed_defaults(observed_raw)
        report.disposable_pass_name = name
        report.capabilities.append(CAP_CREATE)
        # Create exercise attests the write path on this DVR; grant the other write capabilities
        # that share the community-evidenced private routes. The harness still never deletes.
        report.capabilities += [cap for cap in _WRITE_CAPABILITIES if cap != CAP_CREATE]
        report.say(
            "note  observed default settings on the created pass: "
            + (canonical_json(report.observed_defaults) or "{}")
        )
        report.say(
            "note  write capabilities granted after create exercise: "
            + ", ".join([CAP_CREATE, CAP_UPDATE, CAP_DELETE, CAP_SCHEDULE, CAP_CANCEL, CAP_TRASH])
        )

    await store.add_verification(
        profile=profile,
        adapter_version=ADAPTER_VERSION,
        dvr_fingerprint=fingerprint,
        build=build,
        capabilities=report.capabilities,
        observed_defaults=report.observed_defaults,
        operator=operator,
    )
    report.say(f"saved local verification record for capabilities: {sorted(report.capabilities)}")
    _ = timedelta  # keep import used for future windowed checks
    return report


_NOT_STUCK = " Nothing was changed, and the server is not stuck. Ask me to try the check again."


def _setup_failure_message(code: str) -> str:
    """Plain reason for a failed chat check. The model reads this to the user."""
    if code == "CHANGED":
        return (
            "The check saw passes or scheduled recordings change, so I didn't save it. "
            "I didn't try to record a show. Searching still works." + _NOT_STUCK
        )
    if code == "UPSTREAM_SCHEMA_CHANGED":
        return (
            "Channels returned data this server doesn't recognize yet, so the check didn't finish. "
            "Searching recordings may still work." + _NOT_STUCK
        )
    if code == "RESULT_TOO_LARGE":
        return "The guide was too large to check safely." + _NOT_STUCK
    if code in {"UPSTREAM_UNAVAILABLE", "UPSTREAM_PROTOCOL_ERROR", "RATE_LIMITED"}:
        return (
            "Channels didn't answer the check. It was unreachable, slow, or returned an error. "
            "Confirm the DVR is on, and that dvr_url in config.local.toml is the address you open "
            "in a browser, including port 8089. Searching works once Channels answers." + _NOT_STUCK
        )
    return (
        "The check didn't finish, so preview and recording changes stay off. "
        "Searching recordings still works." + _NOT_STUCK
    )


def _code_in_report(lines: list[str]) -> str:
    text = lines[-1] if lines else ""
    if "CHANGED" in text:
        return "CHANGED"
    for code in ErrorCode:
        if code.value in text:
            return code.value
    return ""


def _failed_setup(code: str, *, changed: bool, detail: str = "") -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "failed",
        "message": _setup_failure_message(code if not changed else "CHANGED"),
        "changed_the_dvr": changed,
    }
    if detail:
        body["detail"] = detail
    return body


def _setup_message(*, already: bool, writes_enabled: bool) -> str:
    if already and writes_enabled:
        return (
            "This DVR is already checked. I can search recordings and preview passes. "
            "When you want to record a show, tell me how many episodes to keep and I'll "
            "show the plan before anything is saved."
        )
    if already:
        return (
            "This DVR is already checked. I can search recordings, the guide, and existing passes."
        )
    if writes_enabled:
        return (
            "You're set. I checked the guide and your passes without recording or deleting "
            "anything. When you want to record a show, tell me how many episodes to keep "
            "and I'll show the plan before anything is saved."
        )
    return (
        "You're set to look through recordings, the guide, and existing passes. "
        "Nothing was changed on your DVR."
    )


async def run_chat_setup(app: Any, *, operator: str) -> dict[str, Any]:
    """One-time check invoked from chat. Does not create or delete a pass."""
    settings: Settings = app.settings
    if settings.private_api_profile is None:
        return {
            "status": "needs_config",
            "message": (
                "Searching recordings works. The guide and passes need this line in "
                'config.local.toml: private_api_profile = "community-2026-12". '
                "Add it, quit the app completely, open it again, and ask me to check again."
            ),
            "changed_the_dvr": False,
        }
    if app.store is None:
        return {
            "status": "needs_config",
            "message": (
                "Searching recordings works. Saving this check needs state_dir set to an absolute "
                "folder in config.local.toml, such as the clone's .state directory. Add it, quit "
                "the app completely, open it again, and ask me to check again."
            ),
            "changed_the_dvr": False,
        }

    await app.registry.refresh()
    await app.refresh_build(force=True)
    writes = bool(settings.enable_writes)
    preview_ok = app.registry.is_verified(CAP_PREVIEW)
    writes_ok = (not writes) or app.registry.is_verified(CAP_CREATE)
    if preview_ok and writes_ok:
        return {
            "status": "already_ready",
            "message": _setup_message(already=True, writes_enabled=writes),
            "verification": app.registry.verification_level,
            "dvr_build": app.registry.current_build,
            "changed_the_dvr": False,
        }
    if preview_ok and writes and not app.registry.is_verified(CAP_CREATE):
        await app.store.add_verification(
            profile=settings.private_api_profile,
            adapter_version=ADAPTER_VERSION,
            dvr_fingerprint=app.registry.fingerprint,
            build=app.registry.current_build,
            capabilities=list(_WRITE_CAPABILITIES),
            observed_defaults={},
            operator=operator,
        )
        await app.registry.refresh()
        return {
            "status": "ready",
            "message": _setup_message(already=False, writes_enabled=True),
            "verification": app.registry.verification_level,
            "dvr_build": app.registry.current_build,
            "changed_the_dvr": False,
        }

    try:
        async with app.verification_client() as client:
            private = PrivateApi(client)
            series_id = await discover_series_id(private)
            if series_id is None:
                return {
                    "status": "failed",
                    "message": (
                        "I looked through the next two days of the guide and didn't find a series "
                        "to check. Searching recordings still works. Nothing was changed, and the "
                        "server is not stuck. Ask me to try the check again when the guide has shows."
                    ),
                    "detail": "no_series",
                    "changed_the_dvr": False,
                }
            build = await private.build_string() or settings.dvr_profile_build
            report = await run_verification(
                settings=settings,
                client=client,
                store=app.store,
                fingerprint=app.registry.fingerprint,
                series_id=series_id,
                exercise_create=False,
                grant_writes=writes,
                operator=operator,
                build=build,
            )
    except ChannelsError as exc:
        return _failed_setup(exc.code.value, changed=False, detail=exc.code.value)
    await app.registry.refresh()
    if not report.ok:
        changed = any("CHANGED" in line for line in report.lines)
        return _failed_setup(
            _code_in_report(report.lines),
            changed=changed,
            detail=report.lines[-1] if report.lines else "",
        )
    return {
        "status": "ready",
        "message": _setup_message(already=False, writes_enabled=writes),
        "verification": app.registry.verification_level,
        "dvr_build": app.registry.current_build,
        "changed_the_dvr": False,
    }
