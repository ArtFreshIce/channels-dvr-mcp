# Channels DVR MCP — implementation design

Design document version: 0.3 · Research date: December 6, 2026 (America/New_York) · Review log: §16–§17

Status: implementable and implementation-aligned through `0.4.0` (reads, preview/create, update/delete/schedule/cancel/trash, pass matches, in-chat `channels_setup`, trusted-stdio chat approval). Intended hosts are local stdio on Windows, macOS, and Linux, plus a Linux amd64 NAS container for web and phone clients. Daily use has been fully tested on local macOS. The `v0.4.0` tag did not publish a GHCR image or a PyPI package. Community-evidenced private mutations stay gated by `channels_setup` or local `verify`; the manifest still has no project-verified live build. Compatibility claims are limited to the synthetic fake DVR and whatever an operator verifies locally (§11.1). This document specifies a project, not a certified security product.

## 1. Goals, boundaries, and decisions

Build an independent, public open-source Python MCP server for Channels DVR. Develop on macOS; run continuously as a Linux AMD64 container on the user's Synology DS918+. Production must work with the Mac powered off. The local stdio server also runs on Windows, macOS, and Linux. Channels DVR remains the owner of media, scheduling, guide ingestion, retention, and recording state.

Required workflows:

- Search library and upcoming guide content, including people and keywords.
- Inspect scheduled recordings, failures, existing passes, and duplicate candidates.
- Preview a proposed series pass, then create it only under explicit write authorization.
- Eventually modify passes, schedule individual airings, cancel jobs, and trash recordings through verified adapters and appropriate confirmations.
- Explain unavailable capabilities and incomplete search coverage without fabricating results.

No Plex, PlexAPI, HDHomeRun, tuner-control library, or companion MCP dependency. Other MCPs may be orchestrated by the host but are outside this service. No transcoding, streaming proxy, direct media filesystem access, arbitrary HTTP tools, shell tools, provider passwords, scraping account logins, automatic cleanup, or DVR administration in v1. No mass deletion or permanent trash purge in v1.

Use the standalone `fastmcp` package (`from fastmcp import FastMCP`), Pydantic v2, `pydantic-settings`, `aiosqlite`, and one lifecycle-managed `httpx.AsyncClient`. Do not confuse standalone FastMCP with `mcp.server.fastmcp`. Baseline Python 3.12; CI additionally tests 3.13. Resolve exact compatible dependency versions and commit `uv.lock` in milestone M0; never inherit the Plex project's dependency pins. The reviewed FastMCP line is **4.x** (4.2.7 on the research date; it requires Python ≥3.11, depends on `mcp` 2.x and uses `httpx2` internally for JWKS fetches). Pin `fastmcp>=4.2,<5` and let the lockfile pin the exact release; FastMCP behaviors relied on (§9) must be covered by tests so an upgrade that changes them fails CI. The project's own DVR client stays on `httpx` so it is independent of FastMCP's internal HTTP stack. Package name: `channels-dvr-mcp` (still unpublished on PyPI as of 0.4.0), import package `channels_dvr_mcp`, CLI `channels-dvr-mcp`.

Default execution is stdio, read-only. NAS mode is authenticated Streamable HTTP at `/mcp`, behind TLS, run in FastMCP's stateless mode so every request is independently authenticated and there is no session identifier to hijack (§9.2). Legacy SSE is not a v1 requirement. One configured DVR per process and one process per state database simplify identity and mutation coordination. Separate instances can target separate DVRs.

## 2. Research evidence and Plex comparison

### 2.1 Method and ranking

Queried the [GitHub repository search API](https://api.github.com/search/repositories?q=plex%20mcp%20in%3Aname%2Cdescription&sort=stars&order=desc&per_page=30), ordered by stars (92 matches; inspected the top 30), and directly retrieved repository metadata for candidates mentioned in the preceding discussion. Counts below are the observed snapshot, not a permanent ranking. Search is bounded and can miss repositories without these terms. Stars measure interest, not correctness or security.

| Repository | Stars | GitHub license metadata | Relevance |
|---|---:|---|---|
| [bardesss/arr-mcp](https://github.com/bardesss/arr-mcp) | 168 | MIT | Broader media-stack MCP, including Plex; highest relevant broad-stack result |
| [MrRobotoGit/tiramisu](https://github.com/MrRobotoGit/tiramisu) | 166 | NOASSERTION | BitTorrent/FUSE product mentioning Plex and MCP; not a dedicated Plex management MCP |
| [vladimir-tutin/plex-mcp-server](https://github.com/vladimir-tutin/plex-mcp-server) | 165 | MIT | Most-starred dedicated Plex MCP found; primary source-review reference |
| [niavasha/plex-mcp-server](https://github.com/niavasha/plex-mcp-server) | 59 | MIT | Dedicated alternative; metadata/tree inspected |
| [djbriane/plex-mcp](https://github.com/djbriane/plex-mcp) | 8 | No license identified by API | Lower-ranked dedicated candidate |
| [aminamos/plex-mcp-server](https://github.com/aminamos/plex-mcp-server) | 1 | MIT | Prior discussion candidate |
| [dustinhansen/plex-mcp](https://github.com/dustinhansen/plex-mcp) | 0 | MIT | Prior discussion candidate |
| [rollecode/plex-mcp](https://github.com/rollecode/plex-mcp) | 0 | MIT | Prior discussion candidate |
| [jbeker/plex_mcp](https://github.com/jbeker/plex_mcp) | 0 | No license identified by API | Python alternative; no reuse authorized by metadata alone |

Primary reviewed revision: `vladimir-tutin/plex-mcp-server@c28e2610c6dcdfcd454efab5394248a1a275cc73`. Review covered entry point, auth, library and media implementation, profile source, packaging, OAuth validation and HTTP tests, and LICENSE; this is a targeted review, not a full security audit. The actual repository uses the MCP SDK and custom transport wiring; it is not evidence that standalone FastMCP is required.

### 2.2 Applicable lessons and attribution

The following are original design adaptations rather than copied source:

| Inspected source at pinned revision | Observation | Channels design decision |
|---|---|---|
| [entry point](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/plex_mcp_server.py) | Domain modules and shared Host/Origin transport protection | Separate tools from adapters; enforce transport checks consistently |
| [library.py](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/modules/library.py) | Explicit filters, paging metadata, mutually exclusive watch filters | Typed bounded queries with stable paging and documented semantics |
| [auth.py](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/modules/auth.py) | Async discovery/JWKS, issuer validation; audience check conditional on config | Delegate JWT validation to supported library; require audience in HTTP mode |
| [media.py](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/modules/media.py) | Deletion can directly call `media.delete()`; some async functions use synchronous requests | Add server-enforced preview/approval; use async HTTP throughout |
| [OAuth tests](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/tests/test_oauth_validation.py) | Local key/discovery fixtures and failure testing | Test token rejection, key rotation and issuer outage without live credentials |

[LICENSE](https://github.com/vladimir-tutin/plex-mcp-server/blob/c28e2610c6dcdfcd454efab5394248a1a275cc73/LICENSE) is MIT, copyright 2025–2026 Vladimir Tutin. Attribute architectural inspiration in README and `docs/credits.md` with repository, revision and reviewed paths. If source is later copied or substantially adapted, retain its copyright and complete MIT notice in `THIRD_PARTY_NOTICES.md` and distributed artifacts, identify affected files and modifications. This specification incorporates no copied implementation. API metadata saying MIT is not a substitute for reviewing a file's actual license before reuse. Do not copy from unlicensed candidates. Do not copy OAuth proxy code, global mutable configuration, unrestricted deletion, or synchronous network calls in async handlers.

## 3. Channels API evidence ledger

Evidence levels:

- **D — documented:** official vendor page specifies the endpoint; not runtime-verified here.
- **C — community evidenced:** concrete forum request, response, or maintainer statement; unstable contract and not runtime-verified here.
- **H — hypothesis/discovery required:** no sufficient request/response evidence; never register an executable adapter based on the name alone.
- **V — locally verified:** reserved for successful contract tests against a named DVR build. No endpoint in this document has V status yet.

### 3.1 Official read surface

| Method/path | Evidence | Contract consumed by v1 |
|---|---|---|
| `GET /api/v1/shows` | D [Shows](https://getchannels.com/docs/server-api/resources/shows/) | JSON array; show identity/name and library counts |
| `GET /api/v1/shows/{id}` | D, same source | Single show object |
| `GET /api/v1/shows/{id}/episodes` | D, same source | Episode array within a show |
| `GET /api/v1/episodes` and `/{id}` | D [Episodes](https://getchannels.com/docs/server-api/resources/episodes/) | Array/object; library episodes include imports, so use `source=recordings` for recordings |
| `GET /api/v1/movies` and `/{id}` | D [Movies](https://getchannels.com/docs/server-api/resources/movies/) | Array/object; movie metadata and recording state |
| `GET /api/v1/jobs` and `/{id}` | D [Jobs](https://getchannels.com/docs/server-api/resources/jobs/) | Array/object; upcoming recording workers and nested content |

**Review re-verification (December 6, 2026).** The Shows, Episodes, Movies and Jobs pages were re-read in full. Findings that change the design: (1) example payloads show `created_at`/`updated_at`/`last_watched_at`/`last_recorded_at` in **milliseconds** for shows, episodes and movies, while job `start_time`/`end_time` are **seconds** and job `updated_at` is **milliseconds** — these are documented-example evidence (D), still not runtime-verified; (2) episode and movie objects expose the **absolute filesystem `path`**, `image_url`, `thumbnail_url` (a relative `/dvr/files/{id}/preview.jpg` for episodes, an absolute LAN URL for movies) and a `commercials` array — none of these may ever reach an MCP client (§5.1); (3) the Movies page documents no `locked` property and its `release_year` is a string in prose but an integer in the example, so movie lock state is **unknown**, not false; (4) the jobs `item` example is a partial episode with no `id`; (5) job `id` examples (`"1677195000-231"`) are opaque strings; (6) movies accept the same `watched`/`favorited`/`verified`/`source` filters as episodes and sort by `date_added` or `date_released`.

The [official introduction](https://getchannels.com/docs/server-api/introduction/) labels the API beta, describes an API Explorer under Support, and states that local-network requests currently have no authentication. This is the reason MCP authentication cannot protect the underlying DVR from other LAN clients. Preserve a network boundary around the DVR itself.

Do not assume an upstream limit/offset protocol. The pages reviewed document lists, selected filters and sorting, not a universal pagination mechanism. Apply our pagination after fetching a bounded snapshot. For episodes use documented `watched`, `favorited`, `verified`, `source`, `sort`, `order`; source values include `recordings`, `imports`, `playon-cloud`, `stream-links`, `stream-files`. Show sorting supports `alpha`, `date_added`, `date_released`, `date_watched`, `date_updated`. Translate only explicitly supported filters; local filtering handles text queries. Movies have a separate adapter and must not inherit all episode fields or query options without fixtures.

### 3.2 Community endpoints and unresolved mutations

| Method/path | Evidence and known shape | Release policy |
|---|---|---|
| `GET /dvr/rules` | C [maintainer reply](https://community.getchannels.com/t/api-available/4563); passes | Read after shape verification |
| `GET /dvr/rules/{id}` | C [example](https://community.getchannels.com/t/duplicate-recordings-same-day-different-channel/31113) | Read after identifier verification |
| `GET /dvr/jobs` | C, API-available reply | Optional enrichment, not interchangeable with `/api/v1/jobs` |
| `GET /dvr/files` | C [database discussion](https://community.getchannels.com/t/database-questions/33572) | Existing files, not complete deletion history |
| `GET /dvr/programs` | C, same discussion | Recorded-program memory; schema needs fixture; used conservatively for duplicates |
| `GET /devices/ANY/guide?time={epoch_seconds}&duration={seconds}` | C [guide parameters](https://community.getchannels.com/t/xmltv-from-channels/21679/4) and [JSON example](https://community.getchannels.com/t/api-request-through-home-assistant/47236) | Array of channel/airings groups; bounded window, local filtering |
| `POST /dvr/rules/test` | C [working example](https://community.getchannels.com/t/picking-the-correct-tvc-guide-stationid-for-a-channel/32068) | Candidate non-mutating preview; disable until side-effect verification |
| `POST /dvr/rules/new` | C [creation and padding](https://community.getchannels.com/t/remote-series-pass-modification/26393) | Write gate; verify body/response and re-read |
| `PUT /dvr/rules/new` with top-level `SeriesID` | Conflicting C [reported non-working example and correction](https://community.getchannels.com/t/remote-creation-of-series-pass/25634/4) | Do not implement as fallback |
| `DELETE /dvr/files/{id}` | C [deletion example](https://community.getchannels.com/t/having-an-issue-with-prune-missing-recordings-from-ui-and-terminal/42824) | Destructive gate; trash versus permanent effects require verification |
| Pass update/delete; individual airing scheduling; job cancel; watched-state changes | H: exact methods, paths, bodies and side effects not established by this research | Discover through authorized UI network capture; unavailable until V |
| Server build/status and channel-lineup endpoint | H for exact stable contract used by this project | Optional capability; no invented `/api/v1/status` or lineup path. A best-effort `GET /status` probe (H: widely reported, undocumented) may supply a build string; any failure means "build unknown", never an error, and the build string is only ever used to *invalidate* a local verification record, never to grant trust |

Do not confuse the Channels client remote-control API with the DVR server API or similarly named APIs belonging to Dispatcharr or other products.

### 3.3 Wire schemas and discrepancies

These are minimal adapter inputs, not assertions that every field is always present. Preserve unknown fields only inside restricted fixture/debug storage; never return arbitrary raw objects to MCP clients.

```text
ShowWire:
  id: string; name: string
  episode_count?, number_unwatched?: integer
  release_year?: string | integer  # prose/example disagree
  updated_at?, created_at?, last_recorded_at?: number
EpisodeWire:
  id: string; show_id?, program_id?, title?, episode_title?, channel?: string
  duration?: number; playback_time?: integer
  watched?, favorited?, completed?, processed?, locked?, corrupted?: boolean
  genres?, tags?, categories?, cast?: array[string]
  season_number?, episode_number?: integer; summary?, full_summary?, original_air_date?: string
  created_at?, updated_at?, last_watched_at?: number
  # Present on the wire but NEVER modeled or returned: path, image_url,
  # thumbnail_url, commercials, content_rating-derived URLs.
MovieWire:
  id: string; title?, program_id?, summary?, full_summary?, channel?: string
  duration?: number; watched?, completed?, corrupted?: boolean
  release_year?: string | integer; created_at?, updated_at?, last_watched_at?: number
  # No documented `locked`: movie lock state is unknown (null), see §6.3.
JobWire:
  id: string; name: string | integer
  start_time?, end_time?, duration?, updated_at?: number
  channels?: array[string]; channel?, error?: string
  skipped?, failed?: boolean; item?: EpisodeWire | MovieWire | partial content
GuideGroupWire (C):
  Channel: object with Number and optional ChannelID, DeviceID, Name
  Airings: array[object]; known fields include Title
RulePreviewAiringWire (C):
  Time?, Duration?, Title?, SeasonNumber?, EpisodeNumber?, EpisodeTitle?,
  SeriesID?, ProgramID?  # exact types/requiredness to be captured
PassWire (C):
  opaque id mapping to verify; Name?, EQ?, Paused?, PaddingStart?, PaddingEnd?
```

Official job prose calls `name` an integer while its example is text. Its example mixes epoch-second start/end with millisecond `updated_at`, and nested job content need not have a recording ID. Never instantiate a required-ID recording model for an upcoming job's `item`. Store raw timestamps internally and normalize by a **field-specific unit map**, not a universal magnitude guess. The map is keyed by `(resource, field)` and each entry records its unit and evidence level; initial entries (all D-by-example): job `start_time`/`end_time` = seconds; job `updated_at` = milliseconds; show/episode/movie `created_at`/`updated_at`/`last_watched_at`/`last_recorded_at` = milliseconds; guide airing `Time` = seconds (C). Every converted value must also pass a plausibility window (2000-01-01 to 2100-01-01 UTC after conversion); a value outside the window yields null plus a `TIMESTAMP_OUT_OF_RANGE` warning, which catches a build that silently changes unit. Fields absent from the map yield null and an `UNKNOWN_TIME_UNIT` warning. IDs are opaque strings: show, guide SeriesID, program, rule, job, and file IDs are separate namespaces even when their text matches. A library show ID must not be silently used as a pass SeriesID.

Known community / locally observed creation bodies (illustrative; still require operator verification on the target build):

```json
{"Name":"Example Series","EQ":{"SeriesID":"123456","Tags":"New"},"PaddingStart":60,"PaddingEnd":120,"Paused":false}
```

```json
{"Name":"Tim McGraw","EQ":{"Cast":"Tim McGraw"},"KeepNum":3,"KeepOnly":"last","Limit":3,"PaddingStart":0,"PaddingEnd":0,"Paused":false}
```

```json
{"Name":"Ken Burns Documentaries","EQ":{},"IN":{"Summary":"Ken Burns"},"KeepNum":3,"KeepOnly":"last","Limit":3}
```

The community maintainer specifies padding in seconds. Supported create fields are allowlisted (`EQ`/`IN`/`NE`/`NI`/`GT`/`LT` keys above, plus `KeepNum`/`KeepOnly`/`Limit`/`Rerecord`/`Priority`/`Duplicates`/`Paused`/`Image`). Do not invent further field names. `Image` is create-only on live Channels (PUT update does not persist artwork); the adapter surfaces `image_requires_recreate` / `recreate_suggestion` instead of a false success. The test endpoint's returned airings are matches, not proof that all will be scheduled or recorded.

## 4. Architecture and repository

```text
MCP host
  -> stdio OR TLS gateway -> authenticated /mcp
  -> FastMCP tools -> policy -> domain services
  -> documented adapter / versioned private adapter
  -> fixed-target HTTP client -> Channels DVR:8089
                         |
                SQLite operation journal
```

```text
src/channels_dvr_mcp/
  __init__.py __main__.py cli.py server.py config.py app.py
  auth.py policy.py errors.py logging.py ratelimit.py
  timeutil.py netpolicy.py cache.py cursors.py envelope.py text.py
  fake_dvr.py                          # synthetic upstream for demos and CI
  models/{wire,domain,tools}.py
  api/{client,public,private,capabilities,routes}.py
  services/{library,guide,passes,duplicates,operations,write_actions,approval,verify}.py
  tools/{read,write,runtime}.py
  state/database.py                    # schema + migrations inline (user_version)
  contracts/manifest.json              # packaged with the wheel (importlib.resources)
tests/{unit,integration}/              # security cases live under integration/
tests/fixtures/                        # synthetic only until a build is captured
docs/{api-evidence,compatibility,security,development,deployment,credits,
      installation,user-guide,configuration,tools-reference,troubleshooting}.md
README.md DESIGN.md LICENSE THIRD_PARTY_NOTICES.md SECURITY.md
CONTRIBUTING.md CODE_OF_CONDUCT.md CHANGELOG.md SUPPORT.md
pyproject.toml uv.lock Dockerfile compose.yaml .env.example config.example.toml
.github/workflows/{ci,security,release}.yml
.github/{ISSUE_TEMPLATE,PULL_REQUEST_TEMPLATE.md,CODEOWNERS}
```

Dependency direction: tools call services; services enforce policy and call adapter interfaces; adapters alone know HTTP paths and wire capitalization. Authentication produces immutable `Principal(subject, scopes, transport)` from trusted transport context, never tool arguments. Configuration is loaded once, injected, and immutable for process lifetime. DVR URL changes require restart and invalidate plans. Lifespan initializes HTTP pools and SQLite and closes both on shutdown.

SQLite contains plans, approvals, operations, verification records and audit events — not the full library. Single local volume, WAL, schema version via `PRAGMA user_version` under a process lock. On macOS and Linux the database is 0600 and the state directory is 0700. On Windows both get a protected ACL that grants only the current user, and new files in that directory inherit it. Never place it on SMB/NFS. Use `aiosqlite` so persistence does not block the event loop. One active mutation worker; no multi-replica writes in v1. A per-state-dir file lock (`flock` on Unix, `LockFileEx` on Windows) refuses a second process against the same database.

## 5. External MCP contracts

### 5.1 Common types and limits

All tool inputs forbid unknown fields. IDs: 1–128 characters, no control characters, slash, backslash or traversal segments; encode as one path segment. Text query: 1–200 characters after trimming, Unicode normalized, case-insensitive literal matching, no caller-provided regex. Page limit defaults 25, range 1–100. Summary text capped at 2,000 characters, title at 512. Tool result cap 256 KiB; reduce returned page size and return a cursor rather than silently truncate records.

Each success returns structured content, plus a short text rendering generated from that same object:

```json
{
  "schema_version":"1.0",
  "request_id":"uuid",
  "data":{"items":[],"next_cursor":null},
  "meta":{"as_of":"2026-12-07T01:00:00Z","stale":false,"complete":true,
          "coverage_start":null,"coverage_end":null,"warnings":[]}
}
```

The timestamp is illustrative. Times returned to clients use UTC RFC3339 with explicit units in field names where numeric. A requested display timezone is an IANA identifier; reject naive local timestamps, ambiguous DST times, and invalid zones. Opaque cursors bind snapshot ID, filter hash, index, principal and expiry with an HMAC; no caller-controlled URLs. The HMAC key is 32 random bytes generated per process start and never persisted, so cursors do not survive a restart (documented; a restart returns `CURSOR_EXPIRED`). A "snapshot" is the filtered, sorted, already-normalized result list held in the bounded in-memory LRU (§7.1) under a random snapshot ID; a cursor never refers to the DVR again, so paging cannot trigger additional upstream I/O or return a different dataset mid-iteration. Cursor TTL five minutes; expired/evicted cursors return `CURSOR_EXPIRED`, never restart silently. A cursor presented with different filters than it was minted for is `INVALID_ARGUMENT`. Stable sort uses requested key plus resource kind and ID.

Domain objects (all optional values are explicit null when unknown):

- `Recording`: `id`, `kind: episode|movie`, `title`, `episode_title`, `show_id`, `program_id`, `channel`, `duration_seconds`, `watched`, `completed`, `locked`, `corrupted`, `recorded_at`, `updated_at`. Required: id/kind/title (fallback title is "Unknown title"). Never a path, image URL, thumbnail URL or media URL; the wire-to-domain mapping is an explicit field allowlist, so new upstream fields cannot leak. `locked` is null for movies (undocumented upstream). Free-text fields (`title`, `episode_title`, summaries, cast, tags) are untrusted data: they are length-capped, control/bidi characters stripped, and always returned inside structured data, never concatenated into instructions or error messages.
- `Show`: `id`, `name`, `episode_count`, `unwatched_count`, `updated_at`.
- `Job`: `id`, `name`, `start_at`, `end_at`, `candidate_channels`, `selected_channel`, `skipped`, `failed`, `error_summary`, `program_id`. Do not equate unknown state with false.
- `Airing`: adapter-generated stable `airing_ref`, guide `series_id`, `program_id`, `title`, `episode_title`, `channel`, `start_at`, `end_at`, `tags`, `cast`; nullable identity fields block scheduling if required.
- `Pass`: `id`, `name`, supported normalized criteria, `paused`, padding seconds, `has_unsupported_fields`, `revision_hash`.

### 5.2 Read tools

`Page` below means `{items: T[], next_cursor: string|null}` inside the common envelope. All reads require `channels:read`; all have `readOnlyHint=true`, `destructiveHint=false`. Annotations assist clients but do not grant authority.

| Tool | Input contract | Output / behavior |
|---|---|---|
| `channels_capabilities` | `{}` | Adapter build, available/blocked features and reasons, effective write policy; no secrets or private URL |
| `channels_health` | `{}` | MCP health, DVR reachability, last successful read, capabilities; not tuner diagnostics |
| `channels_list_shows` | `query?:string, limit?:int, cursor?:string` | `Page<Show>`; literal name/summary search |
| `channels_list_recordings` | `kind?:episode|movie, show_id?:ID, query?:string, watched?:bool, limit?, cursor?` | `Page<Recording>`; source=recordings only; show filter invalid for movie-only |
| `channels_get_recording` | `kind:episode|movie, id:ID` | `Recording` plus bounded descriptive details (summary, genres, tags, cast, season/episode numbers, original air date) |
| `channels_list_jobs` | `start?:RFC3339, end?:RFC3339, failed?:bool, limit?, cursor?` | `Page<Job>`; overlap interval `[start,end)`; max 31 days |
| `channels_list_passes` | `query?:string, limit?, cursor?` | `Page<Pass>`; private API capability required |
| `channels_list_pass_matches` | `pass_id:ID` | Guide matches via verified `POST /dvr/rules/test`; not a recording promise |
| `channels_search_guide` | `query:string, start:RFC3339, end:RFC3339, channels?:ID[1..50], limit?, cursor?` | `Page<Airing>`; max 7 days, fetch in <=8-hour chunks; search title, summary, episode title, cast |
| `channels_check_duplicates` | `program_id?:ID, series_id?:ID, title?:string, episode_title?:string, original_air_date?:date` | Evidence records with `exact|possible|unknown`, source and completeness; require at least program_id or title |
| `channels_get_operation` | `operation_id:UUID` | Principal-bound operation status and sanitized result |
| `channels_get_plan` | `plan_id:UUID` | Principal-bound plan state (`prepared|approved|rejected|expired|executed`), expiry, approval status, executable flag and blockers. Added in review: without it a model cannot learn that the operator approved or rejected a plan (§6.3) |

If a required capability is disabled, return `UNSUPPORTED_CAPABILITY` before a network call. Guide coverage is the actual observed window, not merely the requested window; no results never proves a program will not air. A search with missing cast data cannot establish a complete performer search. Full library queries can be bounded without asserting completeness.

### 5.3 Plans and write tools

Use a single discriminated `channels_prepare_change` tool with `action` selecting an input schema; no freeform HTTP body. In read-only mode preparation is allowed using safe reads only. State creation for a local preview is not a DVR write.

| Action | Payload | Required enabled capability at execution |
|---|---|---|
| `create_pass` | `name:string[1..120], series_id?:ID, new_only?:bool, match?:{eq?,in?,ne?,ni?,gt?,lt?}, padding_start_seconds:int[0..3600]=0, padding_end_seconds:int[0..3600]=0, paused:bool=false, keep_num?, keep_only?, limit?, rerecord?, priority?, duplicates?, image_url?` (requires `series_id` or non-empty `match`) | Verified pass creation + preview + duplicate evidence |
| `update_pass` | `pass_id:ID, expected_revision:string, patch:{name?,paused?,padding_?,match?,retention?,image_url?}` — Image is create-only; image-only patches return `image_requires_recreate` | Verified update method; match patches merge operators |
| `delete_pass` | `pass_id:ID, expected_revision:string` | Verified deletion semantics; destructive |
| `schedule_airing` | `airing_ref:ID` | Verified schedule endpoint and fresh airing identity |
| `cancel_job` | `job_id:ID, expected_revision:string` | Verified cancel, distinguishing active recording from future schedule; destructive |
| `trash_recording` | `kind:episode|movie, recording_id:ID, expected_revision:string` | Verified file identity and trash behavior; destructive |

An action whose adapter is still H returns an `UNSUPPORTED_CAPABILITY` error naming the discovery work package, not an executable plan. The action enum is nevertheless part of the published input schema from v0.1 so that enabling an action later is not a schema change. v0.1 may ship reads first; full v1 requires create-pass workflow, while other actions remain explicitly disabled until their milestone gates pass.

Preparation returns `plan_id`, normalized action, exact targets, before/after diff, affected jobs, duplicate findings, preview coverage, known/unknown effects, risk classification, expiry, `revision_hash`, `approval_required`, and `executable`. Expiry is five minutes. A local-only estimate is clearly marked `preview_mode=local_estimate` and cannot satisfy the create-pass execution gate. Server rule-test preview is permitted only after proven non-mutating; its HTTP POST is separately allowlisted even in read-only mode. Otherwise preparation reports `executable=false`.

`channels_execute_change(plan_id:UUID, idempotency_key:UUID)` takes no revised payload and no `confirm=true` argument. It requires authenticated scope `channels:write`, explicit process write opt-in, action allowlist, compatible verified adapter, and valid principal-bound approval. Destructive actions additionally require `channels:destructive`, process destructive opt-in, and the destructive approval ceremony below. Output: `operation_id`, `status: succeeded|pending|unknown|failed`, resulting resource ID if verified, and bounded re-read evidence. No success based solely on an HTTP 2xx.

## 6. Pass preview, duplicates and confirmation

### 6.1 Create-pass procedure

1. Resolve a guide SeriesID from search evidence; require the user to choose if titles match multiple series. Do not guess from library show IDs.
2. Normalize requested fields and compare against existing passes. Fingerprint supported criteria using canonical JSON; exclude display name. Exact match returns `already_exists` and its ID, with no create call. Similar or advanced/unparseable rules return `possible_duplicate` for review.
3. Use the verified rule-test endpoint to preview matches. Show sample airings, match counts, date/channel coverage, already-recorded programs, already-scheduled jobs and unknown metadata. Never promise future tuner availability or total recordings beyond known guide data.
4. Identify retention implications. If the installed DVR would apply unknown automatic deletion defaults, block execution until its effective defaults are captured and shown. Keep-count/rerecord settings cannot be silently injected.
5. Obtain approval for the exact immutable plan. Re-read passes, target facts and effective settings immediately before execution. Changed fingerprints, newly discovered duplicates or changed policy invalidate approval.
6. Serialize creation per DVR. Commit operation journal before sending the request; send once; re-list passes and verify the created criteria. Map returned identity only after schema validation. If outcome is ambiguous, stop and reconcile; never submit another creation automatically.

### 6.2 Duplicate semantics

Exact ProgramID match is strong evidence of the same indexed program; it is not proof of equivalent file quality. Exact guide SeriesID plus episode ID is a secondary match only when the mapping is verified. Title/season/episode/air date matches are `possible`, never automatic deletion or permanent suppression. Missing ProgramID yields `unknown`, not "new". Specials, generic sports IDs, repeats on other channels, manual jobs and title changes require tests.

Check current recordings, scheduled jobs, existing passes, and recorded-program memory when supported. Deleted-item history may exist in `/dvr/programs` even though `/dvr/files` lacks the item. Incomplete or unavailable history is reflected in completeness. Do not delete DVR recorded-history entries to force rerecording. Channels ultimately controls its scheduling/duplicate rules; local comparison is advisory.

### 6.3 Human approval boundary

A model can repeat any token returned to it, so a model-visible confirmation nonce or phrase is not proof of human consent. v1 uses an independent operator approval channel for all writes:

- Operator CLI commands (all operate on the state database named by the same configuration the server uses): `plans` (list pending plans), `show PLAN_ID`, `approve PLAN_ID`, `reject PLAN_ID`, `operations` (recent operations), `resolve OPERATION_ID --as succeeded|failed` (operator reconciliation of `unknown` outcomes; never resubmits upstream), `verify` (§11.1), `healthcheck`, `check-config`, `fake-dvr` (synthetic upstream for demos/CI), and `serve` (default). Approval, rejection, and resolve stay CLI-only and are not reachable through MCP. The compatibility check is also the MCP tool `channels_setup`.
- Local CLI command `channels-dvr-mcp approve PLAN_ID` reads the plan from the state store, prints exact target/diff/risks and requires an interactive TTY response. Destructive approval requires typing `DELETE <resource-kind> <exact-id>` (or `CANCEL job <id>`); no stdin piping, environment auto-approval or MCP approval tool.
- On NAS, the operator invokes this command through authenticated administration access. This requires no always-on Mac; any authorized admin terminal may be used. Future browser approval must authenticate the operator, protect against CSRF, and bind the same plan; it is not part of the v1 build.
- Approval stores principal, DVR fingerprint, action/body hash, target revision, expiry and approver audit identity (OS user, hostname, timestamp). One-time use; atomic consume. Approval does not extend plan expiry. The plan expiry (five minutes) is deliberately shorter than a typical operator round trip over SSH; the model re-prepares if it lapses. The operator can run `approve` while the model waits, and the model polls `channels_get_plan`.
- Plan states: `prepared -> approved -> consumed` (on execute) with terminal side exits `rejected` and `expired`. Operations have their own state machine (§7.2). An executed plan cannot be re-approved or re-executed; a second execute with a new idempotency key returns `PLAN_EXPIRED` ("already consumed").
- This protects against an untrusted MCP model. It does not protect against an attacker with NAS admin or state-volume access; they are outside this boundary.

Default refuse to trash locked or currently recording items; an item whose lock state is unknown (all movies, and any item missing `locked`) is treated as locked. No force override in v1. If trash reversibility is unverified, do not call the action "reversible" and leave it disabled. Pass deletion may cancel future recordings even if files remain; show those effects explicitly. Cancellation of a recording is destructive to future captured content.

## 7. Reliability and compatibility

### 7.1 Network policy

HTTP client: connect timeout 3 s, read 15 s for reads and 60 s for writes, write 10 s, pool 3 s; whole tool deadline 30 s for ordinary reads, 60 s for a single write, and 90 s for execute (write plus confirming re-read). Max four upstream requests concurrently; max one mutation. Response cap 16 MiB decompressed, JSON depth 32 and 100,000 collection elements; max 32 MiB aggregate guide fetch. Abort oversized data before parsing and return `RESULT_TOO_LARGE`; advise a narrower window. Do not advertise arbitrary-size libraries as fully supported.

Retry safe GETs at most twice for transport failures, 429, 502/503/504; jittered backoff 0.25–2 s with Retry-After bounded by remaining deadline. No retries for writes, including after timeout, and no method-fallback retries. Verified preview POST may retry only if its adapter explicitly certifies no side effects. A successful read returning HTML is a protocol error, not JSON data.

Cache library snapshots 30 s and guide data 60 s; jobs/passes 10 s. Bounded in-memory LRU total 64 MiB. Return stale reads only when explicitly requested through an eventual documented option; v1 defaults to fail instead. Never use cached facts for final write preconditions. Evict relevant caches after mutation. Five consecutive upstream failures open a 30-second circuit breaker for ordinary reads; health probes allow a single half-open request. Authorization failures do not trigger upstream retries.

### 7.2 Operation journal and concurrency

Persist `(principal, idempotency_key)` uniquely, with request hash and operation result. Same key/same plan returns the original operation; same key/different plan returns `IDEMPOTENCY_CONFLICT`. Retain operation keys for 30 days and reject expired plans; keys do not establish upstream idempotency.

State machine (operations): `executing -> succeeded|failed|unknown`; the plan carries `prepared -> approved -> consumed` (§6.3) and an operation row is created only at execute time, atomically with consuming the approval. Commit `executing` before network dispatch. Restart treats all executing entries as unknown. Reconciliation can use safe reads; never resubmit a write to resolve uncertainty. Do not hold a database transaction across network I/O. Use a durable per-DVR lease plus single worker; an unresolved mutation blocks conflicting changes until reconciled. Cancellation after dispatch also yields unknown unless a response/postcondition proves outcome.

Revision hashes use canonical relevant upstream state. Re-read before dispatch detects most changes, but Channels may lack conditional writes: there is an unavoidable race with its UI or another API client. A process lock cannot lock Channels globally. Document this residual risk; postcondition verification and conservative refusal reduce it.

### 7.3 Errors

Application errors use MCP `isError=true` with a structured `{"schema_version","request_id","error":{code,message,retryable,details}}` object as `structuredContent` plus the same content as safe text (FastMCP `ToolResult(is_error=True)`). Invalid tool parameters use the SDK's validation behavior (FastMCP is configured with strict input validation and `mask_error_details=True` so an unexpected exception can never leak internal text). Unexpected exceptions become `INTERNAL_ERROR` (added in review) with only the request ID. HTTP transport authentication failures remain HTTP 401/403, not upstream tool errors.

Codes: `INVALID_ARGUMENT`, `UNAUTHENTICATED`, `FORBIDDEN`, `WRITE_DISABLED`, `DESTRUCTIVE_DISABLED`, `APPROVAL_REQUIRED`, `PLAN_EXPIRED`, `STALE_PLAN`, `DUPLICATE_FOUND`, `UNSUPPORTED_CAPABILITY`, `UPSTREAM_UNAVAILABLE`, `UPSTREAM_PROTOCOL_ERROR`, `UPSTREAM_SCHEMA_CHANGED`, `NOT_FOUND`, `RATE_LIMITED`, `RESULT_TOO_LARGE`, `CURSOR_EXPIRED`, `IDEMPOTENCY_CONFLICT`, `OUTCOME_UNKNOWN`, `INTERNAL_ERROR`.

Never expose stack traces, raw upstream error bodies, bearer tokens, full filesystem paths or provider URLs in client errors. Internal logs use correlation IDs and redacted exception class information.

## 8. Security design and threat model

Assets: recordings and recording intent, guide/library privacy, MCP credentials, approval records, DVR availability, LAN access. Trust boundaries: host/model to MCP, gateway to application, application to unauthenticated DVR, local state to operator. Library metadata and guide descriptions are untrusted data even if received from the DVR.

| Threat | Required controls | Residual risk |
|---|---|---|
| Prompt injection in metadata | Treat as quoted data; no dynamic tool instructions; typed actions, independent approval | Host may still disclose read results or make misleading suggestions |
| Unauthorized network client | TLS, auth every request, scopes, no direct published backend, Host/Origin checks | Credential theft or privileged LAN access |
| SSRF/path injection | Fixed administrator URL; route allowlist; encoded IDs; no redirects; no arbitrary proxy | Compromised trusted DVR/configuration remains privileged |
| DNS rebinding | Pin configured DVR resolution to allowed addresses; Host and exact Origin allowlist | Network administrator can redirect traffic |
| Token confusion/replay | Audience/issuer/expiry/signature validation, principal-bound sessions, scope intersection | Stolen bearer token works until expiry/revocation |
| Destructive model action | Read-only default; action allowlist; separate destructive gate; independent approval | Admin/operator can authorize the wrong action |
| Resource exhaustion | Size/depth/page limits, concurrency caps, deadlines and rate limits | Very large libraries need narrower queries |
| Supply-chain compromise | Locked dependencies, scans, review, signed releases and provenance | Scanners cannot guarantee clean dependencies |
| LAN bypass of MCP policy | Firewall restrict DVR access; no public port 8089 | Existing authorized LAN clients can still mutate DVR |

Upstream URL is administrator-only, scheme `http` or `https`, explicit hostname/IP and port, no userinfo/query/fragment or arbitrary base path. Allow only configured DVR addresses; reject link-local cloud metadata targets, multicast, unspecified and unexpected public IPs. Loopback is valid for Mac native development; private NAS IP is valid for container access. Validate all DNS answers at startup and on re-resolution; pin connection addresses to prevent validation/connect races. Mechanism: resolve the hostname once, require every answer to be in the allowlist (or loopback for a loopback-only target), connect to the first validated IP literal with the original `Host` header (and, for HTTPS, the `sni_hostname` request extension so certificate verification still targets the real name), and re-resolve every 60 seconds and after any connect failure; any answer outside the allowlist closes the client and fails reads closed until an operator restarts. Allowlist rule: `CHANNELS_ALLOWED_DVR_IPS` may be omitted only when every resolved address is loopback (Mac development); otherwise it is required and every resolved address must fall inside one of its entries (single IPs or CIDRs). Link-local, multicast, unspecified and reserved addresses are rejected even if listed. HTTP proxy environment variables are disabled (`trust_env=false`), redirects disabled, TLS verification enabled. External artwork URLs are never fetched. Use separate HTTP clients and allowlists for OIDC discovery/JWKS; never forward client bearer tokens to Channels.

Read-only enforcement occurs in three layers: tool registration hides write execution unless enabled; services enforce policy on every call; outbound route policy blocks every method/path except approved reads and individually verified no-side-effect preview POST. Hidden tools alone are not security. Input annotations are not authorization. No generic raw API escape hatch.

Logs contain request ID, tool/action, pseudonymous principal, duration, outcome and endpoint template; no titles, searches, raw rules, paths or tokens by default. Log to stderr for stdio. Audit write attempts and decisions with bounded rotation; retain 30 days by default. No telemetry or update checks without opt-in. Sanitize CR/LF and terminal escape characters. Read access reveals household viewing information and must be restricted accordingly.

These controls reduce defined risks. No claim of absolute security, certification or complete audit is made.

## 9. Authentication and transports

### 9.1 Local stdio

Use OS process ownership; no listening port. The MCP host launches the binary with explicit configuration. Do not search arbitrary working directories for `.env` automatically. No banners/logs on stdout. The local principal is configured by the launcher, not supplied by tools. OS access to the process/state is the trust boundary. Concretely: subject `local:<os-user>`, transport `stdio`, scopes = `channels:read`, plus `channels:write` only if `CHANNELS_ENABLE_WRITES` is true, plus `channels:destructive` only if `CHANNELS_ENABLE_DESTRUCTIVE` is true. The administrator policy and the principal therefore agree by construction; the policy gates still run independently on every call.

### 9.2 NAS Streamable HTTP

Use an external OAuth/OIDC authorization server and FastMCP's maintained resource-server integration (`RemoteAuthProvider` + a JWT token verifier); do not implement a custom token issuer. Configure fixed issuer, JWKS/discovery trust and required resource audience. Validate signature using an explicit algorithm allowlist (asymmetric only: RS/PS/ES/EdDSA families; `HS*` and `none` rejected), required expiry, issuer, audience, not-before and bounded clock skew (60 s). Missing claims fail closed.

**Review finding:** FastMCP 4.2.7's stock `JWTVerifier` accepts a token that has **no `exp` claim**, accepts a single algorithm rather than an allowlist, and does not require `sub`. The project therefore wraps it in `StrictJWTVerifier`, which after the library's signature/issuer/audience/scope checks additionally rejects tokens missing `exp`, `iat`-in-the-future beyond 60 s, `sub`, or `iss`/`aud`, rejects `exp` more than 24 hours in the future, and pins the permitted algorithm via configuration (`CHANNELS_OIDC_ALGORITHMS`, default `RS256,ES256`). Tests pin each of these behaviors. JWKS discovery: if `CHANNELS_OIDC_JWKS_URI` is unset, startup fetches `{issuer}/.well-known/openid-configuration` once over HTTPS through FastMCP's SSRF-safe fetcher, requires its `issuer` to equal the configured issuer exactly, and takes `jwks_uri` from it; failure aborts startup. The issuer and JWKS URI must be HTTPS and are never taken from a token. Bound key-cache TTL and rate-limit unknown-key refresh; expired cache plus provider outage denies authentication. Never accept token-controlled `jku` or issuer URLs.

Scopes: `channels:read`, `channels:write`, `channels:destructive`; writes also require read. Effective rights are token scopes intersected with administrator policy and verified capabilities. Authenticate every HTTP method used by MCP. The service runs FastMCP with `stateless_http=True`, so no `Mcp-Session-Id` exists to be stolen or confused across principals; each request carries and is checked against its own bearer token, and the principal is derived per request from the validated `AccessToken`. This costs server-initiated notifications and resumable streams, neither of which this tools-only server uses. Do not treat any identifier as a credential. Public metadata and minimal health routes must reveal no DVR details.

Implement protected-resource discovery and correct bearer challenges using the chosen FastMCP OAuth integration. Plain token verification alone is insufficient to claim client-discoverable OAuth support. [FastMCP token verification](https://gofastmcp.com/docs/servers/auth/token-verification) distinguishes this mode from the full discovery flow. Use [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) as an explicit interoperability baseline; record the actually negotiated revision in tests and do not claim it is the newest revision.

Validate Host and present Origin against exact configured origins (scheme/host/port); reject `null` or malformed origins. A missing Origin may be accepted for authenticated non-browser clients. Do not use wildcard CORS. FastMCP 4.x provides `host_origin_protection`, `allowed_hosts` and `allowed_origins`; they are enabled in strict mode, but because that implementation accepts `*` and glob patterns, configuration validation rejects any wildcard or glob character in `CHANNELS_ALLOWED_HOSTS`/`CHANNELS_ALLOWED_ORIGINS`, and loopback hosts remain implicitly allowed by FastMCP (documented). Request bodies are capped (`max_request_body_size`, 1 MiB). Forwarded headers are not trusted at all unless `CHANNELS_TRUSTED_PROXIES` lists the proxy; nothing in this service needs the client IP because rate limits are per principal. TLS termination may be on the NAS gateway; the internal HTTP leg must remain isolated. [MCP transport requirements](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) govern framing and lifecycle; let the SDK implement them.

HTTP service refuses startup without complete authentication configuration. Development exception is stdio, not unauthenticated LAN HTTP. Internal test token verifiers may exist only in tests. Rate limit defaults: 60 read calls/minute/principal, burst 10; five execute attempts/minute/principal, with bounded global concurrency.

Private LAN/VPN clients are the initial supported deployment. Cloud MCP clients may not reach a private NAS and may require a compatible OAuth flow and separately configured gateway. No promise of cloud-client connectivity until an end-to-end test succeeds. Do not expose DVR port 8089 or add router forwarding as part of default setup. Any future public gateway remains a separately reviewed deployment profile.

## 10. Configuration and deployment

Configuration precedence: explicit CLI non-secret options > environment > explicitly named TOML file > defaults. Unknown settings fail startup. Secrets use mounted files; never CLI arguments. Environment examples contain placeholders only.

| Setting | Default / rule |
|---|---|
| `CHANNELS_DVR_URL` | Required administrator-set origin |
| `CHANNELS_ALLOWED_DVR_IPS` | Required production allowlist; validated native dev loopback supported |
| `CHANNELS_TRANSPORT` | `stdio`; `http` for NAS |
| `CHANNELS_BIND_HOST`, `CHANNELS_PORT` | `127.0.0.1`, `8101`; container may bind `0.0.0.0` on isolated network |
| `CHANNELS_ENABLE_WRITES` | `false` |
| `CHANNELS_ENABLE_DESTRUCTIVE` | `false`; invalid unless writes enabled |
| `CHANNELS_ALLOWED_ACTIONS` | Empty; explicit comma-separated enum |
| `CHANNELS_PRIVATE_API_PROFILE` | None; selects tested contract profile |
| `CHANNELS_STATE_DIR` | Explicit local state path; container `/var/lib/channels-mcp` |
| `CHANNELS_OIDC_ISSUER`, `CHANNELS_OIDC_AUDIENCE` | Required for HTTP |
| `CHANNELS_PUBLIC_URL` | Required canonical HTTPS `/mcp` resource in HTTP deployment |
| `CHANNELS_ALLOWED_HOSTS`, `CHANNELS_ALLOWED_ORIGINS` | Explicit allowlists |
| `CHANNELS_LOG_LEVEL` | `INFO`; debug still redacts secrets |
| `CHANNELS_OIDC_JWKS_URI`, `CHANNELS_OIDC_ALGORITHMS` | Optional JWKS override (HTTPS); allowed signing algorithms, default `RS256,ES256` (§9.2) |
| `CHANNELS_OIDC_ALLOW_PRIVATE_NETWORK` | `false`; only set when the IdP JWKS/discovery is intentionally on a private network |
| `CHANNELS_TRUSTED_PROXIES` | Empty: forwarded headers ignored |
| `CHANNELS_DVR_PROFILE_BUILD` | Optional operator-declared build label recorded by `verify` and shown in capabilities |
| `CHANNELS_AUDIT_RETENTION_DAYS` | `30` |
| `CHANNELS_READ_RATE_PER_MINUTE`, `CHANNELS_READ_BURST` | `60`, `10` |
| `CHANNELS_EXECUTE_RATE_PER_MINUTE` | `5` |

TOML keys are the same names lower-cased without the `CHANNELS_` prefix (`dvr_url = "http://192.168.1.10:8089"`). Unknown TOML keys, and unknown `CHANNELS_*` environment variables, abort startup with an error that names the key (typo protection; the value is never echoed). `CHANNELS_PRIVATE_API_PROFILE` accepts only profile IDs registered in `contracts/manifest.json` (`community-2026-12` initially).

Mac development: install Python 3.12 and uv; `uv sync --frozen` (the `dev` dependency group is included by default); run `uv run channels-dvr-mcp --config ./config.dev.toml --transport stdio`. M0 must implement these exact commands and an example TOML. Do not commit local config, `.env`, credentials, state, captures or media metadata. Use a fake DVR by default; live tests require explicit environment opt-in.

Docker requirements: multi-stage build, slim Python base pinned by digest at release, Linux `amd64`, non-root UID/GID 10001, no compilers in runtime, no Docker socket or recording-directory mounts. Drop capabilities, enable no-new-privileges, read-only root filesystem, bounded tmpfs and state volume. All required Python wheels must work without AVX-only assumptions on the DS918+ target. Build ARM64 optionally for Mac convenience but acceptance requires a native AMD64 NAS smoke test.

Compose template (release engineering must replace image placeholder with published version/digest):

```yaml
services:
  channels-mcp:
    image: ghcr.io/OWNER/channels-dvr-mcp:VERSION
    platform: linux/amd64
    restart: unless-stopped
    user: "10001:10001"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    tmpfs: ["/tmp:size=32m,mode=1777"]
    volumes:
      - ./config.toml:/etc/channels-mcp/config.toml:ro
      - ./state:/var/lib/channels-mcp
    command: ["--config", "/etc/channels-mcp/config.toml", "--transport", "http"]
    ports: ["127.0.0.1:8101:8101"]
    environment:
      CHANNELS_BIND_HOST: "0.0.0.0"
      CHANNELS_ENABLE_WRITES: "false"
      CHANNELS_ENABLE_DESTRUCTIVE: "false"
    mem_limit: 256m
    cpus: 0.50
    pids_limit: 128
    healthcheck:
      test: ["CMD", "channels-dvr-mcp", "healthcheck", "--local"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
    logging:
      driver: json-file
      options: {max-size: "10m", max-file: "3"}
```

This example assumes a host-based TLS proxy reaches NAS loopback. For a containerized proxy, use an explicit shared bridge and remove host port publication; `127.0.0.1` inside a proxy container is not the NAS. The native Channels DVR is reached using its NAS LAN address, not container localhost. Apply DSM firewall rules and test container-to-host reachability. No host networking by default.

DS918+ is the requested x86-64 deployment target; confirm installed DSM, available Docker/Container Manager package, Compose feature support, storage ownership and free memory before installation. Resource caps are initial budgets, not measured consumption. Target idle RSS <=150 MiB and bounded-operation peak below 256 MiB; adjust only after measurements and document results. DVR transcoding must take priority.

`/healthz`: liveness only, no upstream I/O and no sensitive data (`{"status":"ok"}`). `/readyz`: readiness for load balancers; may probe the DVR once and report only `{"status":"ready"|"degraded"}` with HTTP 200/503 — never the DVR URL, IP, build, titles or principal. Docker/Compose `healthcheck` **must** use `/healthz` (or the CLI `healthcheck --local`) so a temporarily unreachable DVR does not become a restart loop. Both routes are unauthenticated custom routes subject to Host validation; keep them on the isolated internal leg and do not publish them through the TLS proxy. The CLI healthcheck (`channels-dvr-mcp healthcheck --local`, stdlib only) requests `http://127.0.0.1:<port>/healthz` with an allowed Host header and exits non-zero on failure; Docker restart policy restarts exited processes, not merely unhealthy ones. Handle SIGTERM with a 20-second drain and journal in-flight mutations as unknown. Back up state and configuration through NAS administration; restored plans/approvals must be invalidated. Preserve operation history for reconciliation. Upgrade by pinned version after backup; disable writes during upgrade, test reads, and explicitly re-enable verified write profiles. Roll back image and compatible state backup together; never downgrade a database blindly.

## 11. API verification gates

Implementation MUST add `contracts/manifest.json` with one record per operation: evidence level, source URLs, method/path template, query/body schema, response schema, side-effect classification, tested DVR build, capture date, fixture hash, adapter version and failure cases. Public docs are evidence, not a guarantee of installed-build behavior.

For every private capability:

1. Obtain the operator's actual server build from its UI or a verified status endpoint. Use Support → API Explorer for documented reads and browser network inspection for a specific requested UI action.
2. Use disposable test passes/recordings on an authorized test DVR. Record before/after rules, jobs, files and recorded history; exclude real household recordings from mutation tests.
3. Capture method, path, headers, request body, status, response body and error behavior. Remove tokens, network identities, titles and paths before committing synthetic fixtures.
4. Confirm ID namespace, field units, required fields, missing/null behavior, empty collections and unknown fields. Explicitly test rule-test non-mutation, create defaults, deletion/trash semantics and rollback limits.
5. Implement an adapter profile with fixture tests and a narrow compatibility declaration. Do not infer compatibility solely from a version string or a successful 200.
6. An untested build disables private writes. Safe reads may continue if shape validation passes, with an unverified-build warning. Re-enable writes only after recorded verification; no unsafe runtime override that skips policy.
7. If upstream state changes or a required schema breaks, quarantine that capability, invalidate pending plans and return a useful error. Do not silently substitute another endpoint or method.

### 11.1 Verification records (added in review)

As written, v0.1 made private writes depend on "V" status while giving no way to obtain it short of editing source — a circular gate that would either ship create-pass permanently dead or invite an override flag. The resolution distinguishes two levels:

- **Project verification** — a `verified` entry in `contracts/manifest.json` naming a DVR build, capture date and fixture hash, committed after the §11 procedure by a maintainer. None exists at v0.2; the shipped manifest lists `community-2026-12` as `evidence: C`, `verified_builds: []`.
- **Local verification record** — a row in the state database created by the MCP tool `channels_setup` or the operator CLI `channels-dvr-mcp verify`. The harness runs against the operator's own DVR: (1) read shape checks for passes/guide/jobs; (2) the **rule-test non-mutation check**: snapshot passes and jobs, POST `/dvr/rules/test` for a SeriesID taken from the guide (chat) or supplied by the operator (CLI), snapshot again and require byte-identical canonical state. Chat setup records preview and, when writes are enabled, the write capabilities, and it does not create a pass. The CLI may still (`--exercise-create`, interactive TTY confirmation) create one clearly named disposable pass, re-read it, and verify the normalized criteria match; the harness never auto-deletes that pass. The record stores profile ID, adapter version, DVR URL fingerprint, optional build string, which checks passed, timestamp, and the operator identity.

A capability is **executable** only if the profile is selected in configuration, the adapter for that action is implemented, and a local verification record covering that capability exists whose DVR fingerprint, profile ID and adapter version equal the current ones and whose build string (when both are known) equals the DVR's current build. Preview (rule-test POST) requires the non-mutation check. Chat setup grants write capabilities after that check when writes are enabled; a create that does not name retention stays blocked until the user says how many episodes to keep, because observed defaults come only from the optional create exercise. A local record is operator attestation about their own installation, not project verification, and is reported as such in `channels_capabilities` (`verification: "local"`). There is no flag that skips this; deleting the record disables the capability.

If no safe test DVR is available, keep writes disabled and use the read-only feature subset; do not represent live-build project verification as complete until a maintainer commits sanitized evidence.

## 12. Testing and quality gates

All PR tests use sanitized/synthetic data and a fake upstream by default. No public CI secrets or access to a home NAS.

| Layer | Required cases |
|---|---|
| Unit | DTO validation, unknown fields, units, null states, ID encoding, literal query semantics, stable sorts, DST boundaries, duplicate classification |
| HTTP contract | Each documented/private profile; empty lists, missing fields, unknown additive fields, wrong types, HTML errors, malformed JSON, mixed timestamp units |
| Read-only policy | Every registered tool and adapter route cannot mutate; direct service invocation also denied; verified preview POST is the only exception |
| Approval | Expired, replayed, altered, cross-user, cross-DVR and stale plans rejected; model cannot approve through MCP; destructive extra gate |
| Reliability | 429/503 retries only for safe reads; timeout after write dispatch yields unknown; crash/restart reconciliation; parallel duplicate create attempts; idempotency conflict |
| Security | Wrong issuer/audience, expired/missing expiry, unsupported algorithm, unknown key storm, auth-provider outage, Host/Origin attacks, redirects, DNS/IP changes, URL/path injection, oversized/deep JSON, log redaction |
| MCP integration | Initialization, tools/list, input and output schemas, actual stdio framing, HTTP auth challenges, structured results and error flags, principal isolation |
| Live integration | Manually enabled against named DVR build; verify read mappings and disposable mutation effects; record compatibility report |
| Deployment | Non-root, read-only root, graceful stop, volume restore, native AMD64 DS918+ operation, TLS proxy and authenticated client call |

Use pytest, pytest-asyncio, respx for httpx, Hypothesis for parsing/ID/cursor/policy properties, Ruff and mypy strict for application code. Target >=90% branch coverage for policy/approval/idempotency and >=80% overall; coverage never substitutes for behavioral cases. Tests must exercise outbound calls and assert no mutation reached the fake DVR when denied. Contract fixtures use schemas authored from verified evidence, not automatically trusting captured payloads.

CI on PR: Python 3.12/3.13 tests on Linux, Python 3.12 tests on Windows and macOS, lint/format, typing, dependency audit, secret scan, Markdown/link checks, build wheel/sdist, install smoke tests, build AMD64 image, container non-root/read-only smoke and image vulnerability scan. External URL checks may be scheduled separately to avoid making transient site downtime a merge blocker. Security scan findings are triaged; no unreviewed critical/high exploitable findings in release artifacts. Pin GitHub Actions by commit SHA; use minimal token permissions. Untrusted fork PRs never receive publish credentials; avoid running fork code in privileged `pull_request_target` jobs.

## 13. Packaging, documentation and open-source standards

Original project code: MIT license, copyright assigned to actual contributors/owner at repository initialization; do not claim ownership of upstream code. Include license files in wheels, source archives and OCI image; maintain third-party notices and SPDX metadata. Channels, Plex and Synology names identify interoperability only; do not imply vendor endorsement. Avoid bundling copyrighted guide dumps or real recording metadata.

Required README: purpose, independence, feature-status matrix, read-only defaults, five-minute stdio start, NAS deployment, configuration reference, tool examples, write approval walkthrough, troubleshooting, tested versions, known risks, license and credits. Provide separate docs for network/auth setup, API evidence, backup/restore, upgrade/rollback, adding adapters, threat model, failure recovery, client interoperability and privacy. Examples must work from a clean checkout and contain no real secrets.

`SECURITY.md`: private vulnerability reporting through GitHub private advisories; supported versions; acknowledge within seven days and aim to assess within fourteen (targets, not guarantees); coordinated disclosure without forced public reporting. Establish real maintainer contacts before release. `CONTRIBUTING.md`: setup, checks, focused PRs, evidence/fixtures required for API changes, no live household data, review process and DCO sign-off. No CLA unless maintainers later choose one. `CODE_OF_CONDUCT.md`: recognized contributor conduct policy with an actual reporting route. Issue templates for bugs, API compatibility and features; PR template covers permissions, tests, docs and API evidence. Protect main branch; review security-sensitive changes independently when another maintainer is available.

SemVer: public tool schemas are API contracts. Additive optional fields may be minor; renamed tools, changed IDs, required parameters or destructive semantics require a major change after 1.0. Deprecate with release notes and at least one minor release where feasible. A newly failing upstream adapter is a compatibility issue, not justification to bypass security gates.

Release workflow: approved version tag -> repeat CI -> build once -> produce wheel/sdist and Linux AMD64 OCI image -> SBOM (CycloneDX or SPDX), checksums and provenance -> trusted PyPI publishing via OIDC and GHCR publishing with minimal permissions -> sign/attest OCI artifacts -> publish release notes and compatibility matrix. Verify clean install from published artifacts and the native NAS smoke test before calling the release supported. Do not put secrets in image layers or build args. Support latest minor and prior minor for security fixes for at least 90 days after replacement, subject to explicitly published maintainer capacity. Dependency updates use reviewed PRs and lockfile diffs; never automatic production image updates.

## 14. Milestones and acceptance criteria

| Milestone | Deliverables | Exit criteria |
|---|---|---|
| M0 — skeleton and evidence | Repository, license, pinned environment, config, fake DVR, contract ledger | Clean Windows, Mac, and Linux install; no Plex/HDHomeRun dependency; stdio initializes; default policy blocks writes |
| M1 — public reads | Library/jobs tools, schemas, paging, redaction | Official-route fixtures and live read smoke pass; source filtering excludes imports; no raw paths; bounds and empty cases tested |
| M2 — private reads and guide | Pass/guide adapters, duplicates, compatibility reports | Actual build captured; safe reads verified; coverage gaps explicit; no false certainty on duplicates |
| M3 — preview and create | Rule-test verification, immutable plans, operator approval, journal | Preview has no DVR side effects; repeated/concurrent request creates at most one pass in controlled tests; timeouts never auto-retry; changes invalidate approval |
| M4 — authenticated NAS | HTTP OAuth, TLS deployment guide, AMD64 image | Unauthenticated/wrong-scope calls rejected; NAS reboot restart and Mac-off test pass; measured memory/cpu; backup/restore tested |
| M5 — optional destructive operations | Individually verified update/delete/schedule/cancel/trash adapters | Disposable end-to-end tests; explicit effects; independent approval; locked/active recording safeguards; unverified actions remain disabled |
| M6 — public release | Documentation, CI, artifacts, SBOM, notices, contribution/security process | Clean-install walkthrough passes; compatibility matrix truthful; no unreviewed release-blocking vulnerabilities; signed/attested artifacts and rollback instructions |

Initial public read-only preview can be released after M0–M2 with clear limitations. A full v1 release requires M0–M4 and M6, including preview/create; M5 features are opt-in additions and must not be advertised until verified.

Definition of done for a capability: typed input/output; cited API evidence; fixture and live compatibility record where required; policy enforced at service and outbound layers; bounded resource use; failure/timeout behavior documented; audit/redaction tests; user documentation and changelog. Definition of done for this design: source/license review and popularity comparison recorded; hypotheses separated from verified evidence; implementation contracts, security boundaries and gates explicit; Markdown delivered without overwriting existing work.

## 15. Operational examples and acceptance scenarios

**Find a recording:** `channels_list_recordings({"query":"documentary","limit":25})` returns recordings only, a stable cursor if needed, and sanitized metadata. Search matches literal content rather than interpreting it as instructions.

**Plan a series:** search guide, choose exact SeriesID, call `channels_prepare_change` with `action=create_pass`. If server-side preview is unverified, report unavailable execution. If verified, show matches/duplicates/retention implications, await operator CLI approval, then execute with a new UUID idempotency key. Read the resulting pass to prove success.

**Delete request under defaults:** execute returns `WRITE_DISABLED` and sends no upstream request. Enabling writes alone still cannot trash; destructive setting, scope, allowlist, verified profile and fresh approval must all pass.

**Lost create response:** operation becomes unknown, caller receives its operation ID, safe reconciliation looks for the planned pass. A retry with the same key returns the same operation; another creation is not automatically sent.

**DVR upgrade:** public reads remain available only if valid; private writes are disabled until the new build is verified. The service explains the missing compatibility proof rather than trying alternative methods.

**NAS reboot:** container restarts, reads recover when DVR is available, persisted executing writes become unknown, stale approvals cannot execute, and no Mac service is needed.

## 16. Review log (v0.1 → v0.2, December 6, 2026)

Scope of the review: every section read against (a) the four official Channels API resource pages, re-fetched; (b) the FastMCP release resolved by `pip` on the review date (4.2.7), whose installed source was read for the behaviors §9 depends on; (c) the Plex reference repository metadata, pinned commit and license (all §2 claims re-checked: commit `c28e2610…` exists; stars 165/168/59 and MIT licenses match); (d) PyPI name availability; (e) internal consistency. No DVR was contacted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| R1 | High | Write gate was circular: writes need "V" status, "V" needs mutation tests, yet no mechanism recorded verification. | §11.1 two-level verification and operator `verify` CLI; no override flag. |
| R2 | High | FastMCP's stock `JWTVerifier` accepts tokens with no `exp`, one algorithm only, no `sub` requirement — contradicts "missing claims fail closed". | `StrictJWTVerifier` wrapper and tests (§9.2). |
| R3 | High | Episode/movie wire objects contain absolute filesystem `path`, image/thumbnail URLs (one absolute LAN URL) and commercial markers. Design said "no path by default" without a leak-proof mechanism. | Explicit allowlist mapping; leak tests over every tool output (§5.1). |
| R4 | High | Model had no way to learn operator approval state; approval is out-of-band. | New `channels_get_plan`; plan state machine (§5.2, §6.3). |
| R5 | Medium | "Normalize by verified unit map" with no verified units would null nearly every timestamp. | Field-specific unit map seeded from official examples (ms vs s) plus plausibility window (§3.3). |
| R6 | Medium | Movie `locked` undocumented; design's `locked: boolean` and "refuse to trash locked" assumed it exists. | `locked` nullable; unknown treated as locked (§5.1, §6.3). |
| R7 | Medium | Host/Origin: FastMCP strict mode still accepts `*`/glob patterns and implicitly allows loopback hosts. | Config validation rejects wildcards; behavior documented and tested (§9.2). |
| R8 | Medium | Session-bound principals in stateful Streamable HTTP add a session-hijack surface for no benefit. | Stateless HTTP mode (§1, §9.2). |
| R9 | Medium | Cursor HMAC key lifetime and snapshot semantics undefined; paging could re-hit the DVR or shift. | Per-process key, in-memory snapshots, cursor never touches upstream (§5.1). |
| R10 | Medium | DNS pinning stated as a goal without a mechanism that survives HTTPS SNI. | IP-literal connect + `Host` + `sni_hostname`, periodic re-resolution (§8). |
| R11 | Medium | `CHANNELS_ALLOWED_DVR_IPS` "required" vs "loopback supported" was contradictory. | Single rule: optional only for loopback-only resolution (§8). |
| R12 | Medium | Stdio principal/scopes unspecified. | §9.1 concrete definition. |
| R13 | Low | Error shape unspecified at the FastMCP layer; unexpected exceptions could leak text. | `ToolResult(is_error=True)` envelope, `mask_error_details`, `INTERNAL_ERROR` (§7.3). |
| R14 | Low | `uv sync --extra dev` is inconsistent with PEP 735 dependency groups. | `uv sync --frozen` with a `dev` group (§10). |
| R15 | Low | Config typo protection and TOML key naming undefined. | §10: unknown keys/`CHANNELS_*` vars fail startup; key naming rule. |
| R16 | Low | User-facing docs (installation, user guide, tools reference, troubleshooting) were not enumerated though required by the definition of done. | Added to §4 layout. |
| R17 | Info | Build string endpoint is unverified. | Best-effort `GET /status`, invalidation-only (§3.2). |

### 16.1 Accepted residual risks and explicit non-goals confirmed by the review

The DVR's own API is unauthenticated on the LAN; this project cannot fix that. Verification requires a DVR the operator controls; until a maintainer commits a project-verified build the shipped value is "community evidence, locally verifiable". Write actions through M5 are implemented against community-evidenced private routes and unlocked by `channels_setup` or local `verify`; there is still no project-verified live build in the manifest. Native DS918+ smoke tests, signed releases, and a live-DVR compatibility report cannot be produced without the target hardware and publishing credentials; they are release checklist items (`docs/deployment.md`), not claims. Pass `Image` cannot be changed via PUT on live Channels — the adapter refuses false success and offers recreate.

### 16.2 Implementation status (as of 0.4.0)

| Milestone | Status at 0.4.0 |
|---|---|
| M0 skeleton and evidence | Done (package, lockfile, fake DVR, manifest, default read-only) |
| M1 public reads | Done against synthetic fixtures |
| M2 private reads and guide | Done against synthetic fixtures; no project-verified live build |
| M3 preview and create | Done with local verification gate + operator approval; advanced match + retention + `image_url` |
| M4 authenticated NAS | Done in code and docs; native DS918+ smoke is an operator checklist item |
| M5 update/delete/schedule/cancel/trash | Done (gated by verify + policy); Image-on-update uses recreate helper |
| M6 public release packaging | Repo, CI, and the release workflow are in place. `v0.4.0` did not publish GHCR or PyPI; Compose builds `channels-dvr-mcp:local` until a digest exists |

See `CHANGELOG.md` for the shipped surface and `docs/compatibility.md` for the truthful compatibility matrix.

## 17. Review log (v0.2 → v0.3, December 6, 2026)

Scope: implementation audit against §1–§15, open-source readiness, and packaging. No live DVR contacted.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| R18 | Medium | Layout listed top-level `contracts/` and `state/migrations.py`; packaging needs the manifest inside the wheel. | Manifest under `src/channels_dvr_mcp/contracts/`; migrations inline in `state/database.py` via `user_version` (§4). |
| R19 | Medium | `/readyz` "nothing about the DVR" conflicted with useful readiness probing and with tests. | Clarify: may probe DVR but response body never identifies it; Docker healthcheck stays on `/healthz` (§10). |
| R20 | Low | Operator reconciliation of `OUTCOME_UNKNOWN` and `fake-dvr` CLI were unspecified. | Documented `resolve` and `fake-dvr` (§6.3). |
| R21 | Low | Rate-limit and private-network OIDC knobs existed in code but not in the config table. | Added to §10. |
| R22 | Low | Open-source checklist incomplete relative to §13 (SUPPORT, issue/PR templates, CODEOWNERS, example config). | Enumerated in §4; files shipped with 0.1.0. |
| R23 | Info | PyPI/GHCR `OWNER` placeholders remain until publishing credentials exist. | Release workflow and compose use `OWNER`; replace at first publish. |

### 17.1 Open-source release bar (must stay green)

- MIT `LICENSE` with real copyright holder; `THIRD_PARTY_NOTICES.md` for dependency licenses; SPDX in package metadata.
- README that a stranger can use in five minutes with the fake DVR; no endorsement of Channels/Plex/Synology.
- `SECURITY.md`, `CONTRIBUTING.md` (DCO), `CODE_OF_CONDUCT.md`, `SUPPORT.md`, issue and PR templates.
- CI: lint, typecheck, tests on 3.12/3.13, coverage floors, dependency audit, container build.
- No secrets, household metadata, or live captures in the repository.
- Compatibility matrix states synthetic vs locally verified vs project-verified honestly.
