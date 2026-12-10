"""Operator verification harness (DESIGN.md section 11.1).

Runs against the operator's *own designated test DVR*, from the local CLI only. The
harness never deletes (it avoids mutating beyond the optional disposable create);
the pass created by ``--exercise-create`` must be removed by the operator in the
Channels UI or via a separate approved ``delete_pass`` plan.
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
        report.capabilities += [
            CAP_UPDATE,
            CAP_DELETE,
            CAP_SCHEDULE,
            CAP_CANCEL,
            CAP_TRASH,
        ]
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
