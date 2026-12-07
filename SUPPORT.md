# Support

This is a volunteer open-source project. There is no paid support contract.

## Where to ask

| Topic | Where |
| --- | --- |
| Usage questions, configuration, MCP client setup | [GitHub Discussions](https://github.com/ArtFreshIce/channels-dvr-mcp/discussions) (or Issues if Discussions are disabled) |
| Bugs | [Bug report](https://github.com/ArtFreshIce/channels-dvr-mcp/issues/new?template=bug_report.yml) |
| API / DVR compatibility | [Compatibility report](https://github.com/ArtFreshIce/channels-dvr-mcp/issues/new?template=compatibility.yml) |
| Feature ideas | [Feature request](https://github.com/ArtFreshIce/channels-dvr-mcp/issues/new?template=feature_request.yml) |
| Security vulnerabilities | [SECURITY.md](SECURITY.md) (private advisory) |

## Before opening an issue

1. Read [docs/troubleshooting.md](docs/troubleshooting.md) and [docs/compatibility.md](docs/compatibility.md).
2. Run `channels-dvr-mcp check-config` and `channels-dvr-mcp healthcheck --local` when relevant.
3. Confirm you are not exposing DVR port 8089 to the public internet.
4. Redact titles, search strings, tokens, IPs and filesystem paths from any logs you share.

## What we cannot help with

- Channels DVR product support (use [getchannels.com](https://getchannels.com/) / the Channels community).
- Synology DSM / Container Manager product support.
- Guaranteeing that community-evidenced private endpoints match your DVR build.
