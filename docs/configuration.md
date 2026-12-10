# Configuration

Precedence: **CLI non-secret overrides > environment > named TOML file > defaults**.

Unknown TOML keys and unknown `CHANNELS_*` environment variables abort startup (typo protection). Values are never echoed in those errors.

TOML keys are the environment names without the `CHANNELS_` prefix, lower-cased (`dvr_url`, `enable_writes`, …).

## Core

| Setting | Default | Notes |
| --- | --- | --- |
| `dvr_url` | required | `http` or `https` origin with host and port; no userinfo/query/fragment |
| `allowed_dvr_ips` | empty | Required unless every resolved address is loopback; IPs or CIDRs |
| `transport` | `stdio` | `stdio` or `http` |
| `bind_host` / `port` | `127.0.0.1` / `8101` | HTTP bind |
| `state_dir` | unset | Required when writes enabled; local filesystem only |
| `log_level` | `INFO` | Debug still redacts secrets |
| `audit_retention_days` | `30` | Audit row retention |
| `dvr_profile_build` | unset | Optional label for capabilities/verify |

## Write policy

| Setting | Default | Notes |
| --- | --- | --- |
| `enable_writes` | `false` | Master write switch |
| `enable_destructive` | `false` | Requires writes; needed for `delete_pass` / `cancel_job` / `trash_recording` |
| `require_cli_approval` | `true` | When `false` (stdio + writes only), prepared plans can execute after chat confirmation — no Terminal `approve` step |
| `allowed_actions` | empty | Explicit enum list, e.g. `create_pass,update_pass,delete_pass` |
| `private_api_profile` | unset | Must be `community-2026-12` when using private APIs / writes |

## HTTP / OIDC

Required when `transport = http`:

| Setting | Notes |
| --- | --- |
| `public_url` | Canonical `https://…/mcp` resource URL |
| `oidc_issuer` | HTTPS issuer |
| `oidc_audience` | Required audience |
| `oidc_jwks_uri` | Optional HTTPS JWKS override |
| `oidc_algorithms` | Default `RS256,ES256`; asymmetric only |
| `oidc_allow_private_network` | Default `false` |
| `allowed_hosts` / `allowed_origins` | Exact lists; no wildcards |
| `trusted_proxies` | Empty = ignore forwarded headers |

## Rate limits

| Setting | Default |
| --- | --- |
| `read_rate_per_minute` | `60` |
| `read_burst` | `10` |
| `execute_rate_per_minute` | `5` |

## CLI overrides

```text
channels-dvr-mcp --config FILE [--transport stdio|http] [--dvr-url URL]
                 [--bind-host HOST] [--port N] [--log-level LEVEL] COMMAND
```

Secret material must not appear on the CLI. This service verifies OIDC with public keys only; it does not store client secrets.
