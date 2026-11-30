# Sharing_atlas: Local LLM Proxy and Dashboard

Sharing_atlas is a self-hosted, multi-provider proxy with a separate administration dashboard. It lets local clients use provider credentials that **you own and are authorized to use**. It is not a hosted service; you run and secure it on your own machine.

## Quick start

### Linux and macOS

```sh
./install.sh
./start-atlas.sh --check
./start-atlas.sh
```

### Windows PowerShell

```powershell
.\install.ps1
.\start-atlas.ps1 --check
.\start-atlas.ps1
```

The installer prepares the Python environment and runs the setup wizard. Enter provider keys only in its local prompt. The launcher checks configuration, starts the proxy and dashboard for the current session, and opens the dashboard. Keep its terminal open; press **Ctrl+C** to stop only the processes the launcher started.

If `--check` reports that `LISTEN_HOST` or `DASHBOARD_HOST` is not loopback, set both to `127.0.0.1` in the project `.env` before using the local launcher. The proxy API has no general-purpose user login; do not expose it to an untrusted network.

## First dashboard setup

The dashboard defaults to `http://127.0.0.1:8080`. On a fresh dashboard database:

1. Run `./atlas/bin/atlas dashboard setup-token` in a local terminal.
2. Enter the one-time token in the dashboard setup page.
3. Choose and confirm an administrator password.

The token is single-use and expires after 15 minutes. Keep it private; do not paste it into chat, documentation, shell history, or a ticket.

## Useful launcher options

```sh
./start-atlas.sh --check     # validate setup without starting services
./start-atlas.sh --no-open   # start services without opening a browser
```

PowerShell accepts the same options, for example `./start-atlas.ps1 --check`.

The launcher is for the current session only. It does not install dependencies, register a boot-time service, rewrite `.env`, overwrite provider key files, or delete runtime data. For persistent service management, use the `atlas` CLI and review the [operations guide](docs/OPERATIONS.md).

## Documentation

- [Documentation index](docs/INDEX.md)
- [Installation and first run](docs/INSTALLATION.md)
- [Configuration reference](docs/CONFIGURATION.md)
- [CLI reference](docs/CLI_REFERENCE.md)
- [Dashboard guide](docs/DASHBOARD_GUIDE.md)
- [Operations and monitoring](docs/OPERATIONS.md)
- [Security guide](docs/SECURITY.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Development guide](docs/DEVELOPMENT.md)
- [Operator diagnostics](docs/OPERATOR_DIAGNOSTICS.md)

## Safety essentials

- Keep the proxy and dashboard on loopback unless you have deliberately configured and reviewed an authenticated network deployment.
- Never commit provider keys, dashboard passwords, setup tokens, or the local `.env` file.
- Provider key files are sensitive; the project writes key files with restrictive permissions. Back them up and share them only through a secure method.
- Request analytics may contain client IP addresses and usage metadata. The separate request inspector can retain request bodies; review its retention settings before enabling or using replay features.
- Use provider accounts and credentials in accordance with their terms and limits.

## Project state

See [`CHANGELOG.md`](CHANGELOG.md) for release notes. The proxy and dashboard are separate processes; `/health` on the proxy and `/api/health` on the dashboard are health probes, not proof that a provider key can successfully complete an inference request.