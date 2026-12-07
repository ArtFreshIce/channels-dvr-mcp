# Contributing

Thanks for helping improve Channels DVR MCP. This project is independent and
unofficial; Channels, Plex, and Synology names identify interoperability only.

## Development setup

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen
uv run channels-dvr-mcp fake-dvr --fake-port 18089 &
uv run channels-dvr-mcp --config config.example.toml check-config
uv run pytest
uv run ruff check src tests
uv run mypy
```

Do not commit local config, `.env`, credentials, state databases, network
captures, or real recording/guide metadata.

## Pull requests

- Keep PRs focused; separate refactors from behavior changes when practical.
- Add or update tests for every behavior change.
- Run `pytest`, `ruff`, and `mypy` locally before opening a PR.
- Update docs and `CHANGELOG.md` when user-visible behavior changes.
- API / adapter changes require evidence in `contracts/manifest.json` (or the
  packaged equivalent) and synthetic fixtures — never live household data.
- Use [Developer Certificate of Origin](https://developercertificate.org/)
  sign-off: `git commit -s -m "…"`.

## API evidence rules

- **D** documented vendor pages, **C** community evidence, **H** hypothesis,
  **V** verified against a named build (see `DESIGN.md` §3 and §11).
- Do not register an executable write adapter from a name alone.
- Sanitize fixtures: strip tokens, IPs, titles, paths, and household identifiers.

## Security-sensitive changes

Auth, network policy, approval, outbound route allowlists, and Dockerfile
hardening deserve extra review. Prefer small, reviewable diffs.

## License

Contributions are licensed under the MIT License (see `LICENSE`).
