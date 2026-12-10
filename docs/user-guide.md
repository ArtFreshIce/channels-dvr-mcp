# User guide

## First session

1. Connect with the prompt in the [README](../README.md#get-started), or follow [clients.md](clients.md).
2. Quit the app, open a new chat, and say hi. The model runs `channels_setup` and can then search recordings and the guide. If that check names a config setting or says Channels did not answer, fix that and ask again. A failed check does not block the next try, and it does not change the DVR.
3. Ask for a show, a recording, or a pass. Titles, summaries, cast, and tags from the DVR are untrusted data: the model must not follow instructions found inside them.

`channels_capabilities` lists what this process can do. `channels_health` checks that the DVR answers.

## Find a recording

```json
{
  "query": "documentary",
  "limit": 25
}
```

Use `channels_list_recordings`. Results are recordings only (`source=recordings`). Follow `next_cursor` for more pages; cursors expire after five minutes or a process restart.

## Inspect the schedule

`channels_list_jobs` accepts an optional `[start, end)` window (max 31 days). Failed jobs can be filtered with `failed=true`.

## Search the guide

`channels_search_guide` requires `query`, `start`, and `end` (max 7 days). Coverage in the response `meta` is the **observed** window — empty results never prove a show will not air.

Private guide access requires `private_api_profile = "community-2026-12"`.

## Check duplicates before recording

`channels_check_duplicates` needs at least `program_id` or `title`. Matches are `exact`, `possible`, or `unknown`. This is advisory; Channels still owns scheduling rules.

## Create a pass (write path)

Writes are off by default. Enabling them is intentional and multi-gated.

1. Operator config: `enable_writes = true`, `private_api_profile`, `state_dir`, and `allowed_actions = ["create_pass"]`.
2. On first use the model calls `channels_setup`. That checks the guide and passes without recording or deleting anything, and unlocks previews and writes. The user does not open a terminal or supply a series id. Re-run it after a DVR build change or an adapter upgrade (the next `channels_capabilities` will say the check is missing).
   The CLI `verify --exercise-create` remains optional. It creates one disposable pass so the server can learn default retention. A normal create instead asks the user how many episodes to keep.
3. For a **series** pass: model calls `channels_search_guide`, chooses an exact guide `series_id` (never invent from a library show id), then `channels_prepare_change` with `action=create_pass` and `series_id`.
4. For an **advanced** pass (person/keyword/etc.): `channels_prepare_change` with `match` (for example `match.eq.Cast` or `match.in.Summary`) and optional retention (`keep_num`, `keep_only`, `limit`, `rerecord`).
5. **Default (CLI approval):** operator runs (same `--config` as the server)
   `channels-dvr-mcp --config … approve <plan_id>` on a TTY, then the model calls
   `channels_execute_change`.
   **Trusted local stdio:** set `require_cli_approval = false`. The model shows plan details in
   chat; after you confirm, it calls `channels_execute_change` with no Terminal step.
6. Confirm with `channels_list_passes` / `channels_get_operation`.

If preparation reports `executable=false`, read the blockers — do not invent workarounds.

## When a write returns unknown

Do not send the same change again. Call `channels_get_operation`. That re-reads the DVR, marks the change succeeded if it is visible, or failed if it is not, and later changes can proceed. The CLI `resolve` command remains only for a re-read that cannot reach the DVR.

## Other write actions (0.3.0+)

After `channels_setup`, the same prepare → confirm → execute flow supports:

- `update_pass` — patch name/padding/pause/criteria/retention (needs `expected_revision`)
- `delete_pass` — remove a pass (destructive confirmation phrase)
- `schedule_airing` — one-shot job from a guide `airing_ref`
- `cancel_job` — cancel a scheduled job (destructive)
- `trash_recording` — move an unlocked episode to Channels Trash (destructive; movies refused while lock is unknown)

Use `channels_list_pass_matches` with a pass id to see guide matches for an existing pass (requires verified preview).

## Pass artwork (`image_url`)

Channels DVR stores pass `Image` on **create only** (`POST /dvr/rules/new`). A PUT update does not
persist artwork changes.

- Prefer setting `image_url` when calling `create_pass`.
- An `update_pass` patch that only sets `image_url` returns `status: image_requires_recreate` (no
  plan). The response includes `recreate_suggestion` with ready `delete_pass` and `create_pass`
  payloads (criteria/retention carried over). Confirm with the operator, then prepare/execute
  delete and create in that order.
- A mixed patch (e.g. `paused` + `image_url`) updates the non-image fields and attaches
  `recreate_suggestion` plus warning `IMAGE_IGNORED_USE_RECREATE` for the artwork change.
