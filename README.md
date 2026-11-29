# Atlas proxy and dashboard

Sharing_atlas is a local multi-provider LLM proxy with a separate management dashboard. The startup launcher starts both services for the current session and opens the dashboard in your browser.

## First-time setup

Run the installer once so the project virtual environment and provider configuration are ready:

- Linux/macOS: `./install.sh`
- Windows PowerShell: `./install.ps1`

The installer may prompt for provider keys and an administrator password. Enter secrets only in its local prompts; do not put them in shell history, this README, or chat. The installer does not need disposable accounts or generated third-party credentials.

## Start both services

- Linux/macOS: `./start-atlas.sh`
- Windows PowerShell: `./start-atlas.ps1`

The launcher checks the existing configuration, starts the proxy and dashboard if they are not already healthy, and opens the dashboard. Keep the launcher terminal open; press **Ctrl+C** to stop only the processes that this launcher started. If a service was already running, the launcher leaves it alone.

Useful options:

```sh
./start-atlas.sh --check     # validate dependencies and local-only binds; start nothing
./start-atlas.sh --no-open   # start services without opening a browser
```

PowerShell accepts the same options, for example `./start-atlas.ps1 --check`.

## Addresses and first dashboard login

The dashboard defaults to `http://127.0.0.1:8080`. The proxy address and port come from the effective proxy configuration; the launcher prints the health result when it starts.

On a fresh dashboard database:

1. Generate a one-time token in a local terminal: `./atlas/bin/atlas dashboard setup-token`.
2. Paste it into the dashboard's **Setup token** field.
3. Choose and confirm an administrator password in the dashboard page.

The token expires after 15 minutes and can be used once. Keep it out of chat and logs.

## Safety and behavior

- Both listeners must bind to `127.0.0.1`; the launcher refuses a non-loopback bind because the proxy API has no authentication.
- The launcher reads `.env` as simple key/value data; it does not source or execute the file. Existing process environment variables override `.env` values.
- Missing `LISTEN_HOST` and `DASHBOARD_HOST` default to `127.0.0.1`. For Hermes compatibility, missing `FORCE_DEFAULT_MODEL` and `SYSTEM_PROMPT_OVERRIDE_ENABLED` default to `0`.
- It does not install dependencies, register a boot-time service, rewrite `.env`, overwrite key files, or delete runtime data. Logs are appended under `data/`.
- A healthy `/health` response does not guarantee an inference key is available. If requests fail, check the configured provider and authorized key pool with `./atlas/bin/atlas doctor`.
- This launcher starts services for the current session only; it does not configure automatic boot/login startup.

## Manual management

Use the `atlas` CLI and the installer's runtime manager for persistent service installation or lifecycle management. For launcher-managed processes, use the original launcher terminal and Ctrl+C. Logs are written to `data/run.log` and `data/dashboard.log`.
