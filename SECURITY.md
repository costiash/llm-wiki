# Security Policy

## Supported versions

Security fixes are applied to the latest release on `main`.

| Version | Supported |
|---|---|
| `0.1.x` (`main`) | Yes |

## Reporting a vulnerability

Please do not open a public GitHub issue for security vulnerabilities.

Use GitHub's [Private Vulnerability Reporting](https://github.com/costiash/llm-wiki/security/advisories/new) on this repository so details stay private until a fix is ready.

Include:
- The affected component (for example `llm-wiki view`, `readers/web.py`, `doctor.py`, hooks, or `install.sh`)
- Steps to reproduce or a minimal proof of concept
- Any suggested fix or mitigation, if you have one

## Security boundaries

- `llm-wiki view` binds to loopback (`127.0.0.1` / `::1`) by default, serves read-only endpoints with strict `Host`, `Origin`, `Sec-Fetch-Site`, and `Content-Security-Policy` headers, and opens vault files with `O_NOFOLLOW` and vault-boundary checks.
- Web ingestion (`readers/web.py`) resolves DNS before connecting and blocks loopback, private RFC1918, link-local, cloud metadata, multicast, and reserved IP ranges.
- `llm-wiki doctor` runs only hook commands matching an exact allowlist recorded in `.llm-wiki/installed.json`.
- Claude Code hooks guard against accidental workflow violations, not hostile code executing with your local user permissions.
