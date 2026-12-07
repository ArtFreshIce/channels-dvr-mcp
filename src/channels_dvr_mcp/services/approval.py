"""Operator approval ceremony (DESIGN.md section 6.3).

Runs only in the local CLI. It is deliberately unreachable from MCP: a model can repeat any
token it is given, so consent must come from a channel the model cannot drive. Approval needs an
interactive TTY on both stdin and stdout; destructive actions require typing an exact phrase.
"""

from __future__ import annotations

import getpass
import socket
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TextIO

from ..config import DESTRUCTIVE_ACTIONS, Action
from ..errors import ChannelsError, ErrorCode
from ..state.database import PlanRow, StateStore


def operator_identity() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "unknown"
    return f"{user}@{socket.gethostname()}"


def confirmation_phrase(action: str, body: dict[str, Any]) -> str:
    """The exact phrase an operator must type. Non-destructive actions use ``APPROVE``."""
    act = Action(action)
    if act is Action.DELETE_PASS:
        return f"DELETE pass {body.get('pass_id', '')}"
    if act is Action.CANCEL_JOB:
        return f"CANCEL job {body.get('job_id', '')}"
    if act is Action.TRASH_RECORDING:
        return f"DELETE {body.get('kind', 'recording')} {body.get('recording_id', '')}"
    return "APPROVE"


def render_plan(plan: PlanRow, now: float | None = None) -> str:
    result = plan.result
    remaining = max(0, int(plan.expires_at - (now if now is not None else time.time())))
    lines = [
        f"Plan        {plan.id}",
        f"Action      {plan.action}"
        + ("   [DESTRUCTIVE]" if Action(plan.action) in DESTRUCTIVE_ACTIONS else ""),
        f"State       {plan.state}   (expires in {remaining}s, at {result.get('expires_at')})",
        f"Risk        {result.get('risk')}",
        "",
        "Targets     " + _compact(result.get("targets")),
        "Change      " + _compact(result.get("diff", {}).get("after")),
    ]
    preview = result.get("preview") or {}
    lines += [
        "",
        f"Preview     mode={preview.get('mode')} matches={preview.get('match_count')} "
        f"already_recorded={preview.get('already_recorded_count')} "
        f"already_scheduled={preview.get('already_scheduled_count')} "
        f"complete={preview.get('complete')}",
    ]
    for sample in (preview.get("samples") or [])[:5]:
        lines.append("  - " + _compact(sample))
    dup = result.get("duplicate_findings") or {}
    lines += ["", f"Duplicates  verdict={dup.get('verdict')}"]
    for ev in (dup.get("evidence") or [])[:5]:
        lines.append(f"  - {ev.get('match')}: {ev.get('source')}: {ev.get('reason')}")
    retention = result.get("retention") or {}
    lines += ["", "Retention   " + _compact(retention)]
    lines.append("Known       " + "; ".join(result.get("known_effects") or []))
    lines.append("Unknown     " + "; ".join(result.get("unknown_effects") or []))
    if plan.blockers:
        lines += ["", "BLOCKERS    " + ", ".join(plan.blockers)]
    return "\n".join(lines)


def _compact(value: Any, limit: int = 300) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


async def approve_plan(
    store: StateStore,
    plan_id: str,
    *,
    current_fingerprint: str,
    interactive: bool,
    input_fn: Callable[[str], str],
    out: TextIO | None = None,
) -> str:
    """Interactively approve a plan. Returns the approver identity. Raises ``ChannelsError``."""
    stream = out or sys.stdout
    if not interactive:
        raise ChannelsError(
            ErrorCode.FORBIDDEN,
            "Approval requires an interactive terminal (stdin and stdout must be a TTY). "
            "Piped or scripted approval is refused by design.",
        )
    plan = await store.get_plan(plan_id)
    if plan is None:
        raise ChannelsError(ErrorCode.NOT_FOUND, "No such plan.")
    if plan.dvr_fingerprint != current_fingerprint:
        raise ChannelsError(
            ErrorCode.STALE_PLAN, "The plan was prepared for a different DVR configuration."
        )
    if plan.state != "prepared":
        raise ChannelsError(
            ErrorCode.PLAN_EXPIRED, f"The plan is {plan.state}; it cannot be approved."
        )
    if plan.expires_at <= time.time():
        await store.set_plan_state(plan.id, "expired", ("prepared",))
        raise ChannelsError(ErrorCode.PLAN_EXPIRED, "The plan has expired; ask for a new one.")
    if not plan.executable:
        raise ChannelsError(
            ErrorCode.UNSUPPORTED_CAPABILITY,
            "The plan is not executable: " + ", ".join(plan.blockers),
            details={"blockers": plan.blockers},
        )
    print(render_plan(plan), file=stream)
    phrase = confirmation_phrase(plan.action, plan.body)
    answer = input_fn(f"\nType {phrase!r} to approve, anything else to abort: ")
    if answer.strip() != phrase:
        raise ChannelsError(ErrorCode.FORBIDDEN, "Confirmation phrase did not match; not approved.")
    approver = operator_identity()
    approval = {
        "principal": plan.principal,
        "dvr_fingerprint": plan.dvr_fingerprint,
        "action": plan.action,
        "body_hash": plan.body_hash,
        "revision_hash": plan.revision_hash,
        "approver": approver,
        "approved_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if not await store.approve_plan(plan.id, approver, approval):
        raise ChannelsError(ErrorCode.PLAN_EXPIRED, "The plan changed or expired during approval.")
    await store.audit("plan_approved", None, {"plan_id": plan.id, "approver": approver})
    return approver


async def resolve_operation(
    store: StateStore, operation_id: str, outcome: str, operator: str
) -> bool:
    """Operator attestation for an ``unknown`` operation (CLI only)."""
    op = await store.get_operation(operation_id)
    if op is None or op.state != "unknown" or outcome not in ("succeeded", "failed"):
        return False
    result = dict(op.result or {})
    result["resolved_by_operator"] = True
    await store.finish_operation(op.id, outcome, result)
    await store.audit(
        "operation_resolved",
        None,
        {"operation_id": op.id, "outcome": outcome, "operator": operator},
    )
    return True


async def reject_plan(store: StateStore, plan_id: str) -> bool:
    ok = await store.set_plan_state(plan_id, "rejected", ("prepared", "approved"))
    if ok:
        await store.audit(
            "plan_rejected", None, {"plan_id": plan_id, "approver": operator_identity()}
        )
    return ok
