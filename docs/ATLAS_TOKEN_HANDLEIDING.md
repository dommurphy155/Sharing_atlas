# Atlas-proxy token — handleiding

**Wat dit is:** de Atlas-proxy (`proxy.main`, poort 8788) heeft zelf geen
authenticatie — hij geeft gebundelde API-keys uit. Daarom is de token-gate
(`proxy/auth_gate.py`) de beveiligingslaag: **clients die niet via loopback
(127.0.0.1) binnenkomen, moeten een geldig token sturen**. Loopback-clients
(de Hermes `atlas-proxy`-plugin, het dashboard op 8080, de `atlas` CLI)
hebben nooit een token nodig — voor hen verandert er niets.

---

## 1. Waar de token staat

| Wat | Waar |
|---|---|
| Productieve token | `%h/Sharing_atlas/.env`, regel `ATLAS_API_TOKEN=…` |
| Git-veilig | `.env` staat in `.gitignore` — de token komt nooit in git |
| Bestandsrechten | `.env` is `chmod 600`; controleer met `ls -l .env` |
| Back-up | `~/.hermes/security-audit-backup-20261130/config/env.root` (chmod 700) — bevat de originele staat |

De proxy draait als systemd --user-service (`atlas-proxy.service`) en leest die
`.env` via `EnvironmentFile`. **De service opnieuw starten is verplicht** na
een wijziging, anders gebruikt de draaiende process de oude waarde.

## 2. Token aanmaken (eerste keer)

```bash
NEW_TOKEN=$(openssl rand -hex 32)
echo "ATLAS_API_TOKEN=$NEW_TOKEN" >> %h/Sharing_atlas/.env
systemctl --user restart atlas-proxy.service
echo "Jouw nieuwe token: $NEW_TOKEN"   # eenmalig tonen, dan bewaren in je password-manager
```

## 3. Token roteren

```bash
cd %h/Sharing_atlas
NEW_TOKEN=$(openssl rand -hex 32)
# oude regel verwijderen (als aanwezig) en nieuwe toevoegen:
sed -i '/^ATLAS_API_TOKEN=/d' .env
echo "ATLAS_API_TOKEN=$NEW_TOKEN" >> .env
systemctl --user restart atlas-proxy.service
# verplicht: alle LAN-clients bijwerken met de nieuwe token
```

Roteer direct als de token is gelekt (chat, screenshot, log, commit).

## 4. Token gebruiken in clients

Drie vormen — gebruik wat je client ondersteunt:

```bash
# a) OpenAI-standaard (werkt in bijna elke client: Authorization-header)
curl -H "Authorization: Bearer *** http://192.168.1.164:8788/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"openrouter/qwen-qwen2-5-32b-instruct","messages":[{"role":"user","content":"hi"}]}'

# b) eigen header
curl -H "X-Atlas-Token: $TOKEN" http://192.168.1.164:8788/v1/models

# c) query-parameter (voor clients zonder header-mogelijkheid)
curl "http://192.168.1.164:8788/v1/models?access_token=$TOKEN"
```

OpenAI-compatibele CLI's (Codex, Claude Code, aider, OpenWebUI, …): zet
`base_url = http://<lan-ip>:8788/v1` én `api_key = <token>` — de client stuurt
automatisch `Authorization: Bearer *** De proxy negeert die key zelf (hij
gebruikt zijn eigen pool), dus er is geen conflict.

## 5. Verifiëren (na aanmaken of roteren)

```bash
# loopback zonder token -> 200 (lokaal mag altijd)
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8788/health
# LAN zonder token -> 401
curl -s -o /dev/null -w '%{http_code}\n' http://<lan-ip>:8788/health
# LAN met token -> 200
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer *** http://<lan-ip>:8788/health
# status + key-pool gezondheid
curl -s http://127.0.0.1:8788/health | python3 -m json.tool | head -8
```

Weigeringen staan in `proxy/logs/atlas-proxy.log` als
`Auth gate refused … (token missing/wrong)`.

## 6. Troubleshooting

| Symptoom | Oorzaak / oplossing |
|---|---|
| 401 van LAN na token-wijziging | Service niet herstart: `systemctl --user restart atlas-proxy.service` |
| 401 terwijl token klopt | Token verkeerd gekopieerd (geen witruimte); check: `grep -o 'ATLAS_API_TOKEN=.*' .env` |
| Client werkt niet met `Bearer * | val terug op `X-Atlas-Token` of `?access_token=***(§4) |
| Alles 401, ook loopback | `ATLAS_API_TOKEN` staat niet in `.env`, of de gate faalt — check de log; tijdelijk uitschakelen door de regel leeg te maken + restart |
| `/metrics` of `/v1/models` opeens 401 van een monitoring-systeem | De gate dekt ALLE endpoints; remote scrapes hebben ook het token nodig (of scrape via loopback/SSH-tunnel) |
| Proxy wil niet starten met de nieuwe .env | Systaxis in `.env` gebroken (bijv. ontbrekende newline) — herstel uit `~/.hermes/security-audit-backup-20261130/config/env.root` |

## 7. Bewuste keuzes (wat de gate níét doet)

- **Geen gate zonder token:** is `ATLAS_API_TOKEN` leeg/afwezig, dan is de gate
  een no-op en beschermt alleen het bind-adres. Zet altijd een token als je
  breder dan loopback bindt.
- **Loopback-bypass:** bewust — de lokale tooling zou anders overal het token
  moeten kennen. De gate beschermt tegen netwerktoegang, niet tegen lokale
  gebruikers.
- **Bind-adres:** `LISTEN_HOST` staat bewust op `0.0.0.0` (de systemd-unit note
  in de archive legt uit waarom); de code-default is `127.0.0.1`, zodat een
  blote `python -m proxy.main` nooit meer open het netwerk op gaat.