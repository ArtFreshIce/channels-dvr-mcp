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
| `channels_setup` | `channels:read` | In-chat guide/pass check; records verification; does not record or delete |
| `channels_health` | `channels:read` | MCP + DVR reachability summary |
| `channels_list_shows` | `channels:read` | Optional `query`, paging |
| `channels_list_recordings` | `channels:read` | `kind`, `show_id`, `query`, `watched`, paging |
| `channels_get_recording` | `channels:read` | `kind` + `id`; bounded details |
| `channels_list_jobs` | `channels:read` | Optional time window (≤31d), `failed` |
| `channels_list_passes` | `channels:read` | Requires private profile |
| `channels_list_pass_matches` | `channels:read` | Requires private profile + verified preview |
| `channels_search_guide` | `channels:read` | Required query + window (≤7d) |
| `channels_check_duplicates` | `channels:read` | Needs `program_id` or `title` |
| `channels_get_operation` | `channels:read` | Principal-bound |
| `channels_get_plan` | `channels:read` | Principal-bound plan state |

Common paging inputs: `limit` (1–100, default 25), opaque `cursor`.

## Write tools

| Tool | Scopes | Notes |
| --- | --- | --- |
| `channels_prepare_change` | `channels:read` | Builds an immutable plan; may use safe reads / verified preview |
| `channels_execute_change` | `channels:write` (+ destructive scope when applicable) | Default: a human runs the CLI `approve` command first. Trusted local stdio with `require_cli_approval = false` executes after an explicit yes in chat. No payload revision |

### `channels_prepare_change` actions

| Action | Enabled when locally checked | Destructive |
| --- | --- | --- |
| `create_pass` | Yes (local verification); series or advanced `match` (`eq`/`in`/`ne`/`ni`/`gt`/`lt`) + optional retention/`image_url` | No |
| `update_pass` | Yes; `pass_id` + `expected_revision` + `patch` (name/pause/padding/match/retention). Artwork via `image_url` is create-only: image-only → `image_requires_recreate` + `recreate_suggestion`; mixed → non-image update + suggestion | No |
| `delete_pass` | Yes; `pass_id` + `expected_revision` | Yes |
| `schedule_airing` | Yes; `airing_ref` from guide search | No |
| `cancel_job` | Yes; `job_id` + `expected_revision` | Yes |
| `trash_recording` | Yes; `kind` + `recording_id` + `expected_revision` (unlocked episodes only) | Yes |

### `channels_execute_change`

Inputs: `plan_id` (UUID), `idempotency_key` (UUID). Output includes `operation_id` and `status`: `succeeded` | `pending` | `unknown` | `failed`. A write waits up to 60 seconds for Channels to reply. `unknown` is closed by `channels_get_operation`, which re-reads the DVR and does not send the change again.

## Limits (summary)

- Query text: 1–200 characters after trim; literal case-insensitive match
- IDs: 1–128 characters; no path separators
- Tool result cap: 256 KiB
- Guide window: 7 days; job window: 31 days
