# CLI Reference

This reference documents every verified `atlas` subcommand. Only commands confirmed by the dispatcher code and help output are listed. The `atlas` CLI finds the proxy package from its script path and works on Linux, macOS, and Windows (PowerShell).

## Core commands

| Command | Purpose | State change | Safe dry-run |
|---------|---------|--------------|--------------|
| `atlas install` | Interactive proxy setup wizard (bootstrap → keys → start) | Creates `.venv/`, writes `.env`, starts proxy | `--dry-run` |
| `atlas install --dry-run` | Bootstrap virtualenv and deps only | No | Yes |
| `atlas install --check` | Run diagnostics (`atlas doctor`) | No | Yes |
| `atlas install --uninstall` | Stop proxy and remove runtime config | Stops proxy, removes unit/pidfile | Yes |
| `atlas start` | Start the proxy | Starts proxy process | No |
| `atlas stop` | Stop the proxy | Stops proxy process | No |
| `atlas restart` | Restart the proxy (keeps current provider) | Restarts proxy process | No |
| `atlas restart --openrouter` | Restart and switch to OpenRouter | Changes provider, restarts | No |
| `atlas restart --huggingface` | Restart and switch to HuggingFace | Changes provider, restarts | No |
| `atlas restart --huggingface --model PROVIDER/MODEL` | Restart, switch to HF, set model | Changes provider + model, restarts | No |
| `atlas restart --nvidia` | Restart and switch to NVIDIA | Changes provider, restarts | No |
| `atlas restart --nvidia --model MODEL` | Restart, switch to NVIDIA, set model | Changes provider + model, restarts | No |
| `atlas status` | Service + HTTP + key summary | No | Yes |
| `atlas logs` | Tail logs (journald or file fallback) | No | Yes |
| `atlas config` | Show resolved configuration values | No | Yes |
| `atlas doctor` | Diagnose common problems | No | Yes |
| `atlas check` | Diagnostics via `install.sh --check` on the local install | No | Yes |
| `atlas import-key <KEY>` | Append a single key to the provider key file | Appends to key file | No |
| `atlas import-key-file <PATH>` | Append keys from a file (one per line) | Appends to key file | `--dry-run` |
| `atlas import-key-file <PATH> --dry-run` | Preview import without writing | No | Yes |
| `atlas version` | Print version and paths | No | Yes |

**Key import notes:** Imports are append+dedupe — the existing key file is never overwritten. Enter secrets only via the installer's local prompt or `atlas import-key`; do not pass keys on the shell command line (they end up in shell history and process arguments).

## Dashboard commands

| Command | Purpose | State change |
|---------|---------|--------------|
| `atlas dashboard start` | Start the dashboard | Starts dashboard process |
| `atlas dashboard stop` | Stop the dashboard | Stops dashboard process |
| `atlas dashboard restart` | Restart the dashboard | Restarts dashboard process |
| `atlas dashboard status` | Show dashboard status + URL | No |
| `atlas dashboard logs` | Tail dashboard logs (journald or file) | No |
| `atlas dashboard setup-token` | Mint a one-time setup token for first admin creation | Creates token in DB |
| `atlas dashboard change-password` | Change the dashboard admin password (revokes all other sessions) | Updates DB, revokes sessions |
| `atlas dashboard change-port` | Change listen port (updates `.env`) | Edits `.env` |

### Setup token details

- `atlas dashboard setup-token` prints a single-use token valid for 15 minutes to the local terminal.
- The token is only printed once; it cannot be retrieved later.
- Use it on the dashboard setup page with your chosen administrator password.
- Do not paste the token into chat, documentation, shell history, or a ticket. Keep it private.

### Password change details

- `atlas dashboard change-password` prompts for current password, new password (min 12 chars), and confirmation.
- It requires explicit confirmation before changing.
- The change revokes all other active sessions.
- The password is hashed with Argon2; history prevents reuse of the last 5 passwords.

### Port change details

- `atlas dashboard change-port` updates `DASHBOARD_PORT` in the project `.env`.
- The change takes effect on the next dashboard start.
- The proxy port (`LISTEN_PORT`) is unchanged.

## Fuzzy matching

The CLI uses fuzzy matching for subcommands. For example:

- `atlas srt` → `restart`
- `atlas satus` → `status`
- `atlas dashboard srt` → `dashboard restart`

## Cross-platform behavior

- **Linux/macOS:** Systemd (user) when available, pidfile fallback, `systemctl --user` for services.
- **Windows:** PowerShell installer and launcher; no systemd, uses pidfile supervision.
- The proxy's own supervisor is never assumed; the dashboard CLI drives systemd when present and falls back to pidfile.

## Help verification

You can verify every command and flag without changing system state:

```sh
./atlas/bin/atlas --help
./atlas/bin/atlas dashboard --help
./atlas/bin/atlas install --help
```

All commands above exit 0 and do not install, start, or stop services.

## Safety reminders

- **Never pass secrets on the shell command line.** Keys, setup tokens, and passwords end up in shell history and process arguments. Use the installer's local prompt or `atlas import-key`.
- The `atlas` CLI does not install dependencies, register boot-time services, rewrite `.env`, overwrite key files, or delete runtime data unless explicitly requested (e.g., `install`, `import-key`, `uninstall`).
- Provider keys are sensitive; the project writes key files with restrictive permissions. Back them up and share them only through a secure method.
- The setup token is single-use, expires after 15 minutes, and is printed only to the local terminal. Keep it private.
- A healthy `/health` response does not guarantee an inference key is available. If requests fail, check the configured provider and authorized key pool with `./atlas/bin/atlas doctor`.