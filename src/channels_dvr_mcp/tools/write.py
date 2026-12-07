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
            "update_pass, delete_pass, schedule_airing, cancel_job, trash_recording; only "
            "create_pass is currently implemented. Returns the exact diff, duplicate findings, "
            "a preview of what the pass would match (preview.mode shows whether it came from the "
            "DVR or is only a local estimate), retention implications, risk, expiry and blockers. "
            "Nothing on the DVR changes. A human operator must approve the plan with the local "
            "CLI command in approval_command; you cannot approve it and must not ask the user to "
            "paste approval tokens. Plans expire in five minutes."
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
            warnings = []
            if result.get("preview", {}).get("mode") == "local_estimate":
                warnings.append("PREVIEW_IS_LOCAL_ESTIMATE")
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
            "Execute a previously prepared plan that the operator has approved out-of-band. "
            "Takes only plan_id and a fresh idempotency_key (UUID); the payload cannot be changed "
            "and there is no confirm flag. Writes run only if the deployment enables them, the "
            "action is allowlisted, the capability is verified and the approval matches. The "
            "result status is succeeded, failed, pending or unknown; on 'unknown' never "
            "resubmit - call channels_get_operation. Success is proven by re-reading the DVR, "
            "not by an HTTP 2xx."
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
