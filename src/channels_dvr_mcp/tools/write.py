"""Plan/execute tools (DESIGN.md section 5.3).

``channels_prepare_change`` only stores an immutable local plan (safe reads at most) and is
registered in every deployment. ``channels_execute_change`` takes no payload and no
``confirm`` flag; it is registered only when writes are enabled, and the service enforces
policy again regardless of registration.
"""

from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import ToolResult

from ..app import App
from ..envelope import build_meta
from ..models.tools import ChangeInput, UuidStr
from ..policy import Principal
from .runtime import GENERIC_OBJECT, envelope_schema, run_tool


def register_write_tools(mcp: FastMCP, app: App) -> None:
    @mcp.tool(
        name="channels_prepare_change",
        description=(
            "Prepare (never execute) a change as an immutable plan. action is one of create_pass, "
            "update_pass, delete_pass, schedule_airing, cancel_job, or trash_recording. "
            "create_pass accepts a series_id and/or advanced match operators (eq/in/ne/ni/gt/lt) "
            "plus optional retention (keep_num, keep_only, limit, rerecord), image_url, and "
            "settings (padding, paused, priority, duplicates). update_pass needs pass_id, "
            "expected_revision and a patch (name/pause/padding/match/retention). Pass artwork "
            "(image_url) can only be set on create: an image-only update returns status "
            "image_requires_recreate with recreate_suggestion (delete+create payloads); mixed "
            "patches apply non-image fields and attach recreate_suggestion for artwork. "
            "delete_pass/cancel_job/trash_recording need ids plus expected_revision; "
            "schedule_airing needs airing_ref from the guide. Returns the exact diff, duplicate "
            "findings when relevant, a preview (preview.mode shows whether it came from the DVR "
            "or is only a local estimate), retention implications, risk, expiry and blockers. "
            "Nothing on the DVR changes. If approval_required is true, a human must approve via "
            "the local CLI (approval_command); never ask the user to paste approval tokens. If "
            "approval_required is false (trusted stdio), show the plan details and wait for the "
            "operator's chat confirmation before channels_execute_change. Plans expire in five "
            "minutes."
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        output_schema=envelope_schema(GENERIC_OBJECT),
    )
    async def channels_prepare_change(change: ChangeInput) -> ToolResult:
        async def handler(p: Principal) -> tuple[Any, Any]:
            result = await app.operations.prepare(p, change)
            warnings: list[str] = []
            if result.get("preview", {}).get("mode") == "local_estimate":
                warnings.append("PREVIEW_IS_LOCAL_ESTIMATE")
            for w in result.get("warnings") or []:
                if isinstance(w, str) and w not in warnings:
                    warnings.append(w)
            if result.get("status") == "image_requires_recreate":
                warnings.append("IMAGE_REQUIRES_RECREATE")
            return result, build_meta(
                complete=bool(result.get("preview", {}).get("complete", True)),
                warnings=warnings,
            )

        return await run_tool(app, "channels_prepare_change", handler)

    if not app.settings.enable_writes:
        return  # execution is not even listed in the default, read-only deployment

    @mcp.tool(
        name="channels_execute_change",
        description=(
            "Execute a previously prepared plan. Takes only plan_id and a fresh idempotency_key "
            "(UUID); the payload cannot be changed and there is no confirm flag. When "
            "require_cli_approval is enabled, the plan must already be CLI-approved. When it is "
            "disabled (trusted stdio), a prepared executable plan may be executed after the "
            "operator confirmed the details in chat. Writes still require enable_writes, "
            "allowlist, and verification. Status is succeeded, failed, pending or unknown; on "
            "'unknown' never resubmit - call channels_get_operation. Success is proven by "
            "re-reading the DVR, not by an HTTP 2xx."
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        output_schema=envelope_schema(GENERIC_OBJECT),
    )
    async def channels_execute_change(plan_id: UuidStr, idempotency_key: UuidStr) -> ToolResult:
        async def handler(p: Principal) -> tuple[Any, Any]:
            result = await app.operations.execute(p, plan_id, idempotency_key)
            warnings = [result["warning"]] if result.get("warning") else []
            return result, build_meta(complete=result.get("status") != "unknown", warnings=warnings)

        return await run_tool(
            app, "channels_execute_change", handler, rate_class="execute", deadline=90.0
        )
