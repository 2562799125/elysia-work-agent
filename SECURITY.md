# Security Policy

> **Status**: Experimental / Early Access — intended for individual developers in local or trusted private networks (e.g., Tailscale). **Do not expose Master directly to the public internet without TLS, reverse proxy hardening, and strong credentials.**

## Default Safe Posture
- `HOST` defaults to `127.0.0.1` in `.env.example`, `start_local.py`, `master/main.py`, and `mac_mcp/codex_mac_server.py`.
- `start_local.py` refuses weak placeholder `HUB_TOKEN` values (such as `change-me`) when binding to a non-loopback address.
- `mac_mcp/codex_mac_server.py` binds strictly to `127.0.0.1`, defaults its workspace root to the repository directory (instead of `~/Desktop`), strips control tokens from child environments, disables shell tools / subagents / web search / user MCP servers (`-c mcp_servers={}`), and uses HMAC-SHA256 stateless sessions keyed on `CODEX_MAC_TOKEN`.
- Worker subprocesses strip workbench control credentials (`HUB_TOKEN`, `DEVICE_TOKEN`, `WORKER_TOKEN`, `CODEX_MAC_TOKEN`, `API_KEYS`, `DEEPSEEK_KEYS`) before executing shell or agent commands.

## Known Limitations & Threat Model
- **OS isolation**: `WORKSPACE_ROOT` path checks prevent accidental directory escapes, but Worker shell execution runs under the host OS user account and is **not** a container/VM sandbox. Only run trusted commands or use isolated VMs/containers for untrusted tasks.
- **Credential storage**: API provider keys configured via the web panel or macOS settings are stored locally in `master/data/master.db` (excluded from Git via `.gitignore`). API responses and UI panels only expose masked suffixes.
- **Same-account CLI/GUI mutex**: When a CLI account has `shares_gui_account` enabled, the platform blocks launching CLI while the corresponding desktop GUI app is running (and blocks opening that desktop app via the platform while CLI is active) to reduce risk of concurrent session conflicts.

## Reporting a Vulnerability
Please report security issues privately through GitHub Security Advisories (or contact the repository maintainer directly) rather than opening a public issue containing exploit details or credentials.
