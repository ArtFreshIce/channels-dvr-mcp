# Tools reference

All successful tools return a structured envelope:

```json
{
  "schema_version": "1.0",
  "request_id": "uuid",
  "data": {},
  "meta": {
    "as_of": "RFC3339",
    "stale": false,
    "complete": true,
    "coverage_start": null,
    "coverage_end": null,
    "warnings": []
  }
}
```

Errors use MCP `isError` with a structured `error` object (`code`, `message`, `retryable`, `details`). Annotations (`readOnlyHint`, etc.) assist clients; they are **not** authorization.

## Read tools

| Tool | Scopes | Notes |
| --- | --- | --- |
| `channels_capabilities` | `channels:read` | Features, blockers, write policy; no secrets |
| `channels_health` | `channels:read` | MCP + DVR reachability summary |
| `channels_list_shows` | `channels:read` | Optional `query`, paging |
| `channels_list_recordings` | `channels:read` | `kind`, `show_id`, `query`, `watched`, paging |
| `channels_get_recording` | `channels:read` | `kind` + `id`; bounded details |
| `channels_list_jobs` | `channels:read` | Optional time window (≤31d), `failed` |
| `channels_list_passes` | `channels:read` | Requires private profile |
| `channels_search_guide` | `channels:read` | Required query + window (≤7d) |
| `channels_check_duplicates` | `channels:read` | Needs `program_id` or `title` |
| `channels_get_operation` | `channels:read` | Principal-bound |
| `channels_get_plan` | `channels:read` | Principal-bound plan state |

Common paging inputs: `limit` (1–100, default 25), opaque `cursor`.

## Write tools

| Tool | Scopes | Notes |
| --- | --- | --- |
| `channels_prepare_change` | `channels:read` | Builds an immutable plan; may use safe reads / verified preview |
| `channels_execute_change` | `channels:write` (+ destructive scope when applicable) | Requires approval; no payload revision |

### `channels_prepare_change` actions

| Action | Enabled in 0.1.0 when verified | Destructive |
| --- | --- | --- |
| `create_pass` | Yes (local verification) | No |
| `update_pass` | No | No |
| `delete_pass` | No | Yes |
| `schedule_airing` | No | No |
| `cancel_job` | No | Yes |
| `trash_recording` | No | Yes |

### `channels_execute_change`

Inputs: `plan_id` (UUID), `idempotency_key` (UUID). Output includes `operation_id` and `status`: `succeeded` | `pending` | `unknown` | `failed`.

## Limits (summary)

- Query text: 1–200 characters after trim; literal case-insensitive match
- IDs: 1–128 characters; no path separators
- Tool result cap: 256 KiB
- Guide window: 7 days; job window: 31 days
