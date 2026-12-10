# Security Policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.3.x | Yes |
| 0.2.x | Security fixes for 90 days after 0.3.0 when capacity allows |
| < 0.2 | No |

Security fixes are provided for the latest minor release line. Prior minors may
receive security fixes for at least 90 days when maintainer capacity allows; the
support window is restated in each release.

## Reporting a vulnerability

Please report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/ArtFreshIce/channels-dvr-mcp/security/advisories/new)
for this repository.

Do **not** open a public issue for security-sensitive reports.

We aim to acknowledge reports within **7 days** and to complete an initial
assessment within **14 days**. These are targets, not guarantees.

Please include:

- Affected version / commit
- Impact (what an attacker can do)
- Steps to reproduce or a proof of concept
- Whether you are already coordinating disclosure elsewhere

We prefer coordinated disclosure. Please do not publish exploit details until a
fix or mitigation is available, or until we have agreed a disclosure date.

## Non-goals and residual risks

This project cannot make the Channels DVR LAN API itself authenticated. Anyone
who can reach DVR port 8089 can bypass MCP policy. Operators must firewall the
DVR and treat MCP credentials as sensitive household data.

A model that receives library or guide text can still paraphrase that content
to a user. Treat free-text metadata as untrusted data; never paste MCP tokens
into chat prompts.

## Security contacts

Use the private advisory form above. If the advisory form is unavailable, contact
the repository owner listed in `README.md` / GitHub.
