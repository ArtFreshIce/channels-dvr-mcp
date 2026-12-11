# syntax=docker/dockerfile:1.7
# Production image: Linux amd64, non-root, no compilers in the runtime stage.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS builder
WORKDIR /build
RUN pip install --no-cache-dir "uv>=0.9,<0.10"
COPY pyproject.toml uv.lock README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY src ./src
# Export the lockfile with hashes, then build the wheel. The runtime stage installs
# those exact dependencies and the wheel with --no-deps, so pip does not re-resolve ranges.
RUN uv export --frozen --no-dev --no-emit-project -o /dist/requirements.txt \
 && uv build --wheel -o /dist

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="channels-dvr-mcp" \
      org.opencontainers.image.description="Independent MCP server for Channels DVR" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/ArtFreshIce/channels-dvr-mcp"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"
RUN groupadd --gid 10001 channels \
    && useradd --uid 10001 --gid 10001 --home-dir /var/lib/channels-mcp --create-home --shell /usr/sbin/nologin channels \
    && mkdir -p /var/lib/channels-mcp \
    && chown -R channels:channels /var/lib/channels-mcp
COPY --from=builder /dist /tmp/dist
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/dist/requirements.txt \
    && /opt/venv/bin/pip install --no-cache-dir --no-deps /tmp/dist/channels_dvr_mcp-*.whl \
    && rm -rf /tmp/dist /root/.cache
USER 10001:10001
WORKDIR /var/lib/channels-mcp
EXPOSE 8101
ENTRYPOINT ["channels-dvr-mcp"]
CMD ["--config", "/etc/channels-mcp/config.toml", "--transport", "http"]
