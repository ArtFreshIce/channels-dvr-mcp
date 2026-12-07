# Development

See also [CONTRIBUTING.md](../CONTRIBUTING.md) and [DESIGN.md](../DESIGN.md).

```bash
uv sync --frozen
uv run pytest
uv run pytest --cov=channels_dvr_mcp --cov-report=term-missing
uv run ruff check src tests
uv run ruff format src tests
uv run mypy
uv run pip-audit
```

Live tests against a real DVR are opt-in:

```bash
CHANNELS_LIVE_TESTS=1 uv run pytest -m live
```

Never point live mutation tests at household recordings. Use a disposable test DVR.

## Layout

Application code lives under `src/channels_dvr_mcp/`. Tools call services; services enforce policy; only `api/*` knows HTTP paths. Outbound calls must use a key from `api/routes.py`.

## Fake DVR

```bash
uv run channels-dvr-mcp fake-dvr --host 127.0.0.1 --fake-port 18089
```

Integration tests mount the fake DVR via ASGI/`httpx` without opening a real port.
