# Documentation Index

All documentation below describes the checked-in project as installed locally. It is not a hosted service; you run and secure it on your own hardware. Use only provider credentials you are authorized to use. Never paste API keys, setup tokens, admin passwords, or local absolute paths into docs, issues, or chat.

## User guides

| Guide | Audience | Purpose |
|-------|----------|---------|
| [Installation and first run](INSTALLATION.md) | New operators | Complete bootstrap, first launch, and first dashboard login. |
| [Configuration reference](CONFIGURATION.md) | Operators, integrators | Variable-by-variable reference with source, defaults, sensitivity, and reload behavior. |
| [CLI reference](CLI_REFERENCE.md) | Operators, integrators | Every verified `atlas` subcommand with purpose, state change, and safe examples. |
| [Dashboard guide](DASHBOARD_GUIDE.md) | Dashboard users | First setup token, login/session lifecycle, pages, and health probes. |
| [Operations and monitoring](OPERATIONS.md) | Operators | Launcher vs persistent runtime, health checks, logs, request analytics. |
| [Operator diagnostics](OPERATOR_DIAGNOSTICS.md) | Operators | Read-only CLI `python -m tools.atlas_ops health` and `request-log`. |

## Security and architecture

| Guide | Audience | Purpose |
|-------|----------|---------|
| [Security guide](SECURITY.md) | Operators, auditors | Threat boundary, unauthenticated API, credentials, privacy, incident procedure. |
| [Architecture](ARCHITECTURE.md) | Developers, integrators | Request flow, components, optional features, state files. |
| [Development guide](DEVELOPMENT.md) | Contributors | Python setup, tests, frontend build, CI workflows. |

## Troubleshooting

| Guide | Audience | Purpose |
|-------|----------|---------|
| [Troubleshooting](TROUBLESHOOTING.md) | Operators | Symptom → safe diagnostic command → expected signal → next action. |

## Credential rule

Use only provider accounts and credentials you own and are authorized to use. Never paste keys, setup tokens, admin passwords, or private network addresses into this documentation, issues, or chat.