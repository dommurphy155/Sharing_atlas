# Installation and First Run

This guide covers the complete bootstrap, first launch, and first dashboard login. It is written from the project's installer and launcher scripts; every command and flag listed here can be verified by running the installer or launcher with `--help`.

## Supported platforms and requirements

| OS family | Installer | Launcher |
|-----------|-----------|----------|
| Linux | `./install.sh` | `./start-atlas.sh` |
| macOS | `./install.sh` | `./start-atlas.sh` |
| Windows | `.\install.ps1` | `.\start-atlas.ps1` |

Minimum Python: **3.10**. The installers will create a project-local virtual environment at `.venv/` and install dependencies from `requirements.txt`.

## First-time install

Run the installer once:

```sh
# Linux/macOS
./install.sh

# Windows PowerShell
.\install.ps1
```

### What the installer does

1. Creates `.venv/` if missing and installs `requirements.txt`.
2. Prompts for provider API keys (one per line, `sk-...` for OpenRouter). Keys are written to the provider key files under `data/` with restrictive permissions.
3. Runs the setup wizard, which lets you:
   - Choose the default provider (OpenRouter / HuggingFace / NVIDIA)
   - Optionally set an administrator password for the dashboard
   - Optionally start the dashboard
4. Leaves a working `.env` and a populated `data/` directory.

The installer uses local prompts only; it does not need disposable accounts, generated credentials, or anything outside the repo.

### Supported installer flags

| Flag | Purpose |
|------|---------|
| `--help` / `-h` | Print usage and exit. |
| `--dry-run` | Bootstrap virtualenv and deps only; skip the wizard. |
| `--check` | Run diagnostics (same as `atlas doctor`). |
| `--uninstall` | Stop the proxy, remove runtime config, clean up the pidfile. |

The PowerShell installer accepts the same options as named switches: `-DryRun`, `-Check`, `-Uninstall`, `-Install` (default).

## First dashboard login

The dashboard defaults to `http://127.0.0.1:8080`. On a fresh dashboard database:

1. Generate a one-time setup token:
   ```sh
   ./atlas/bin/atlas dashboard setup-token
   ```
2. Open the dashboard in your browser. Paste the token into the **Setup token** field.
3. Choose and confirm an administrator password.

The token is **single-use**, expires after 15 minutes, and is printed only to the local terminal. Do not paste it into chat, documentation, shell history, or a ticket. Keep it private.

## Starting both services

The startup launcher starts the proxy and dashboard for the current session, verifies their loopback health endpoints, and opens the dashboard in the browser.

```sh
# Linux/macOS
./start-atlas.sh

# Windows PowerShell
.\start-atlas.ps1
```

Keep the launcher terminal open. Press **Ctrl+C** to stop only the processes that this launcher started. If a service was already running before the launcher, the launcher leaves it alone.

### Launcher options

```sh
./start-atlas.sh --check     # validate configuration and local-only binds; start nothing
./start-atlas.sh --no-open   # start services without opening the browser
```

PowerShell accepts the same options: `.\start-atlas.ps1 --check`, `.\start-atlas.ps1 --no-open`.

### Loopback enforcement

The launcher reads `.env` as simple `KEY=VALUE` data; it does not source or execute the file. Existing process environment variables override `.env` values.

If `LISTEN_HOST` or `DASHBOARD_HOST` is not set (or is explicitly set to `127.0.0.1`), the launcher enforces loopback-only binds. It **refuses** to start if either is bound to a non-loopback address, because the proxy API has no built-in authentication.

**Safe local values:**
```env
LISTEN_HOST=127.0.0.1
DASHBOARD_HOST=127.0.0.1
```

If you intentionally bind the proxy to a LAN address for client harnesses, you must also set `ATLAS_API_TOKEN` (see [Security guide](SECURITY.md)). The launcher does not manage that configuration; it only validates the local-only case.

## Manual management and persistent services

The launcher is for the current session only. It does not install dependencies, register a boot-time service, rewrite `.env`, overwrite key files, or delete runtime data. Logs are appended under `data/`.

For persistent service installation and lifecycle management, use the `atlas` CLI and review the [Operations guide](OPERATIONS.md).

## Verification

You can verify the installer and launcher help output without changing system state:

```sh
./install.sh --help
./atlas/bin/atlas dashboard --help
./start-atlas.sh --help
```

All commands above exit 0 and do not install or start services.

## Safety reminders

- Enter provider keys only in the installer's local prompt. Do not put them in shell history, this README, or chat.
- The setup token is single-use and expires after 15 minutes. Keep it private.
- A healthy `/health` response does not guarantee an inference key is available. If requests fail, check the configured provider and authorized key pool with `./atlas/bin/atlas doctor`.