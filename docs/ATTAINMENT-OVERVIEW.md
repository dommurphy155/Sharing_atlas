# Doelen die zijn bereikt — Sharing_atlas

Branch `feat/hermes-atlas-operator` · 52 commits · 81 bestanden · +11.251 regels
Per 30 november 2026 · 318 tests, 0 skipped

---

## De 10 features uit het oorspronkelijke plan

| # | Doel | Status | Waar |
|---|------|--------|------|
| — | Multi-provider: openrouter + huggingface + nvidia tegelijk | bereikt | `proxy/config.py` PROVIDERS-registry |
| 1 | Per-request provider/model-override via headers | bereikt | `ATLAS_PER_REQUEST_PROVIDER/MODEL` |
| 2 | Key-affinity / sticky session | bereikt | `proxy/affinity.py`, `/health/affinity` |
| 3 | Prometheus-metrics endpoint | bereikt | `proxy/metrics.py`, `/metrics` (39 series) |
| 4 | Automatische key-health-probe & self-healing | bereikt | `proxy/health.py`, `/health/keys` |
| 5 | Pluggable transform-pipeline | bereikt | `proxy/transforms.py`, `/health/transforms` |
| 6 | Circuit breaker per upstream-provider | bereikt | `proxy/circuit.py`, `/health/circuit` |
| 7 | Multi-tenant namespaces | bereikt | `proxy/namespaces.py`, `/health/namespaces` |
| 8 | Streaming response cache / dedup | bereikt | `proxy/cache.py`, `/health/cache` |
| 9 | Harness-aware request routing | bereikt | `proxy/harness_routing.py` |
| 10 | Request Inspector + dashboard-pagina + replay | bereikt | `proxy/inspector.py`, `Inspector.tsx` |

Feature #10 was het laatste dat voltooid werd (commit `04f708d`).

---

## Operationeel werk

**Operator-CLI** — `atlas_health`, `atlas_logs`, `atlas_request_log`: alleen-lezen
tools voor status, health en request-history, met gemaskeerde keys.

**Documentatie** — `CHANGELOG.md` (Keep-a-Changelog), README voor startup-launcher,
ops-docs voor de read-only tools.

**CI** — twee gescheiden workflows: secret-scanning en unit-tests. De scanner
krijgt uitsluitend `contents: read`.

**Secret-scanner** (`.github/scripts/scan_secrets.py`) — herschreven naar een
sterkteonderscheid:
- `STRONG_PATTERNS` (vaste prefix: `sk-or-`, `nvapi-`, `hf_`, `gh*_`, `AKIA`,
  `-----BEGIN ... PRIVATE KEY-----`) — nooit gezacht
- `GENERIC_PATTERNS` (prose-gevoelig) — enige die allowlist + entropy-filter krijgt
- per-line opt-out `# gitleaks:allow|secrets:ignore|atlas-scan:ignore`
- `--full` modus: scant alle tracked bestanden, niet alleen staged/push

**Systemd-deploy** — `atlas-proxy.service` + `atlas-dashboard.service` onder
`systemd --user`. Paden gecorrigeerd naar `%h/Projects/Sharing_atlas`, het
onmogelijke `CapabilityBoundingSet=` weggehaald (crashte 61× in een loop omdat
de user-manager geen zero-capabilities kan droppen).

**Test-isolatie** — `SystemdUserRuntime(unit_dir=...)` in plaats van monkeypatchen
van `Path.home()`. Het vorige patroon liet een test een fake-unit over de
**live** systemd-unit installeren terwijl die nog groen was.

---

## Bugs gevonden — allen door meten, niet door lezen

Deze kwamen alleen boven door het live te meten. Geen enkele was in de code zichtbaar.

| Bug | Symptoom | Gevonden via |
|-----|----------|--------------|
| Health-check las de verkeerde JSON-vorm | `/health/keys` rapporteerde 0/0 terwijl 6/6 gezond | endpoint écht aanroepen |
| Keypool-health lás één provider | 3 providers + DB + `.env` werden niet gecheckt | de code volgen |
| `umask`-lek in de shuffle | keyfiles kwamen als 0644 op schip | `ls -l` na een shuffle |
| Metric bestond maar werd nooit verhoogd | `atlas_circuit_trips_total` ontbrak in `/metrics` | de export doorzoeken |
| `proxy_unit_status()` loog | "inactive" terwijl de proxy antwoordde | status vs. bereikbaarheid vergelijken |
| LogTail sloeg alles over vóór zijn start | bestaande requests verdwenen uit de weergave | de tail laten rapporteren |
| Request-log was 0664, niet 0600 | andere users konden requests lezen | `stat` op het bestand |
| Allowlist liet key-files door | `*.txt` = "config" → niet gescand | de provider-registry na |
| **22 canary-tests skipden** | "286 passed, 22 skipped" op de box waar de feature aanstond | het skip-aantal zien |
| **`/v1/responses` gaf 500** | de meest gangange input-vorm crashte | de endpoint aanroepen |
| **`stream=True` gaf 500** | `NameError circuit_registry` in de streaming-foutpad | `stream` variëren |

De drie vetgedrukte waren de laatste vondsten en de ernstigste.

De laatste twee deelden een signatuur: een geadverteerd endpoint dat antwoordde,
en dus leef — maar met 500 op de vorm die het meest gebruikt wordt. De tests die
bestonden dekten die paden niet; daarom leken ze te werken.

---

## Wat de fixes bij elkaar verbindt

De health-check die eigen state claimde te lezen maar een andere JSON-vorm las.
De test die de **kapotte** waarde assertiveerde. De metric die bestond maar nooit
werd verhoogd. De 22 tests die over sloegen op precies de box waar de feature
aanstond. De allowlist die de key-files liet passeren omdat ze `*.txt` heten.

Niet één daarvan was in de code zichtbaar. Ze kwamen alleen boven door het live
te meten — een endpoint écht aanroepen, een key in een bestand stoppen, de metric
in de export zoeken, de tests echt draaien.

---

## Rules die uit dit werk zijn gekomen

- **Een metric die liegt is erger dan geen metric** — de trips-counter werd
  geëxporteerd maar nooit verhoogd, en een afwezige serie is niet te
  onderscheiden van een verwijderde metric.
- **Een skip is een stille dekking-gat** — vooral wanneer de feature precies
  daar wél aanstaat. "286 passed, 22 skipped" leest als schoon.
- **Test-isolatie moet expliciet zijn** — monkeypatchen van `Path.home()` liet
  een test de live unit overschrijven terwijl die nog groen was.
- **De bypass moet niet het gevolg zijn van config** — de scankracht moet niet
  afhangen van een allowlist die de bedreiging zelf kan beïnvloeden.
- **Eenzaamheid van features is een bug** — een endpoint dat bereikbaar is maar
  niets consumet, is net zo goed als dood.

---

## Eindstatus

```
atlas-proxy:     active  (systemd --user, 6/6 keys healthy)
atlas-dashboard: active  (systemd --user, 127.0.0.1:8080, auth-gate)
  OK   proxy reachable            ok
  OK   keypool has healthy keys   6/6 healthy
  OK   dashboard database         write/read ok
  OK   file permissions           all 0600
OVERALL: ALL GREEN
```

- 318 tests, 0 skipped (was 283 + 22 skipped onderweg)
- Beide CI-scanstappen schoon (33 diff / 136 volledig)
- 39 `atlas_*` Prometheus-series
- 12/12 `/health/*` en `/admin/*` endpoints live
- `/v1/responses` en `stream=True` verifiëerd werkend
- Werkplaats: alleen de parallelle sessie's ongecommitte auth-gate-werk