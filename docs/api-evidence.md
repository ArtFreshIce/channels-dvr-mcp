# API evidence

Canonical machine-readable ledger: `src/channels_dvr_mcp/contracts/manifest.json`.

Evidence levels (from `DESIGN.md` §3):

| Level | Meaning |
| --- | --- |
| **D** | Documented on an official Channels server API page |
| **C** | Community evidenced (forum request/response or maintainer statement) |
| **H** | Hypothesis — no executable adapter from the name alone |
| **V** | Locally/project verified against a named DVR build |

## Official documented reads (D)

- [Shows](https://getchannels.com/docs/server-api/resources/shows/)
- [Episodes](https://getchannels.com/docs/server-api/resources/episodes/)
- [Movies](https://getchannels.com/docs/server-api/resources/movies/)
- [Jobs](https://getchannels.com/docs/server-api/resources/jobs/)
- [Introduction](https://getchannels.com/docs/server-api/introduction/) (beta; LAN requests currently unauthenticated)

## Community private surface (C)

Referenced community threads are listed per-operation in the manifest (`source_urls`). Treat shapes as unstable until verified on your build.

## Write actions (C, locally verified)

`create_pass`, `update_pass`, `delete_pass`, `schedule_airing`, `cancel_job`, and `trash_recording` are implemented against community-evidenced private routes. Operators unlock them with `channels_setup` in chat (or `channels-dvr-mcp verify` on a designated test DVR). Manifest `unregistered_actions` is empty in 0.3.0.

## Redaction rules for contributors

Never commit: tokens, household titles, filesystem paths, LAN URLs with identifying hosts in fixtures that ship publicly, or raw HAR captures. Prefer synthetic data shaped like production.
