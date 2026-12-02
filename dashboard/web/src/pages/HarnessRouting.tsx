import { useEffect, useState } from "react";
import { Sliders } from "lucide-react";
import { api } from "../lib/api";
import { Card, PageHead, Badge, Toggle, Modal, PasswordField } from "../components/ui";
import { useToast } from "../components/Toast";

const LABELS: Record<string, string> = {
  claude_code: "Claude Code",
  codex: "Codex",
  hermes: "Hermes",
  cursor: "Cursor",
  generic: "Generic / other clients",
};

// The two togglable fields, per harness. An entry value beats the global
// .env flags; an absent entry means the global flags apply to that harness.
const FIELDS: { key: string; label: string }[] = [
  { key: "force_default", label: "Force default model" },
  { key: "system_prompt_override_enabled", label: "System prompt override" },
];

type Row = {
  name: string;
  configured: boolean;
  force_default: boolean | null;
  system_prompt_override_enabled: boolean | null;
  effective_force_default: boolean;
  effective_override: boolean;
};

export default function HarnessRouting() {
  const [state, setState] = useState<any>(null);
  const [err, setErr] = useState("");
  const [ask, setAsk] = useState<{ row: Row; field: string; value: boolean } | null>(null);
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  async function load() {
    try {
      setState(await api.harnessRouting());
      setErr("");
    } catch (e: any) {
      setErr(e.message);
    }
  }
  useEffect(() => {
    load();
  }, []);

  function request(row: Row, field: string, value: boolean) {
    setAsk({ row, field, value });
    setPw("");
  }

  async function confirm() {
    if (!ask) return;
    setBusy(true);
    try {
      await api.setHarnessRouting(ask.row.name, { [ask.field]: ask.value }, pw);
      setAsk(null);
      setPw("");
      await load();
      toast(
        `${LABELS[ask.row.name] || ask.row.name}: actief binnen ~10 seconden (hot-reload)`,
        "ok",
      );
    } catch (e: any) {
      toast(e.message || "Wijzigen mislukt", "bad");
    } finally {
      setBusy(false);
    }
  }

  async function reset(row: Row) {
    const p = prompt(`Admin password — routing-entry voor ${row.name} verwijderen:`);
    if (!p) return;
    setBusy(true);
    try {
      await api.resetHarnessRouting(row.name, p);
      await load();
      toast(`${row.name}: entry verwijderd — globale flags gelden weer`, "ok");
    } catch (e: any) {
      toast(e.message || "Verwijderen mislukt", "bad");
    } finally {
      setBusy(false);
    }
  }

  const rows: Row[] = state?.harnesses ?? [];
  const g = state?.global ?? {};

  return (
    <div>
      <PageHead
        title="Harness routing"
        sub="Per-harness schakelaars voor model-forcing en prompt-override. De proxy laadt dit bestand elke 10 seconden op — geen herstart nodig."
      />

      <Card>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 24, alignItems: "center" }}>
          <Badge tone={g.force_default_model ? "warn" : "ok"}>
            Global force default: {g.force_default_model ? "AAN" : "UIT"}
          </Badge>
          <Badge tone={g.system_prompt_override_enabled ? "warn" : "ok"}>
            Global prompt override: {g.system_prompt_override_enabled ? "AAN" : "UIT"}
          </Badge>
          <span style={{ opacity: 0.6, fontSize: 12 }}>
            {g.reachable
              ? "Globale flags zijn het .env-postuur (Configuration-pagina). Een harness zonder entry erft die"
              : "Proxy niet bereikbaar — globale flags onbekend, entries worden als UIT getoond"}
          </span>
        </div>
        <div style={{ marginTop: 8, fontSize: 11, opacity: 0.5 }}>
          {state?.path}
        </div>
      </Card>

      {err && <Card><div style={{ color: "var(--bad, #f66)" }}>{err}</div></Card>}

      {rows.map((row) => (
        <Card key={row.name}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <Sliders size={14} />
            <strong>{LABELS[row.name] || row.name}</strong>
            <Badge tone={row.configured ? "ok" : "muted"}>
              {row.configured ? "entry" : "globale flags"}
            </Badge>
            {row.configured && (
              <button className="icon-btn" onClick={() => reset(row)} disabled={busy}
                title="Entry verwijderen — globale flags gelden weer">
                Reset
              </button>
            )}
          </div>
          <div style={{ display: "flex", gap: 32, marginTop: 12, flexWrap: "wrap" }}>
            {FIELDS.map((f) => {
              const effective = f.key === "force_default"
                ? row.effective_force_default
                : row.effective_override;
              const own = f.key === "force_default"
                ? row.force_default
                : row.system_prompt_override_enabled;
              return (
                <Toggle
                  key={f.key}
                  checked={effective}
                  onChange={(v) => request(row, f.key, v)}
                  disabled={busy}
                  label={f.label}
                  sub={
                    own === null
                      ? `erft globaal (${effective ? "aan" : "uit"})`
                      : `entry: ${own ? "aan" : "uit"}`
                  }
                />
              );
            })}
          </div>
        </Card>
      ))}

      {ask && (
        <Modal
          onClose={() => setAsk(null)}
          title={`${LABELS[ask.row.name] || ask.row.name} — schakelaar ${ask.field === "force_default" ? "force default model" : "prompt override"}`}
          actions={
            <>
              <button className="btn" onClick={() => setAsk(null)}>Annuleren</button>
              <button className="btn primary" onClick={confirm} disabled={busy || !pw}>
                {busy ? "Bezig…" : "Toepassen"}
              </button>
            </>
          }
        >
          <p style={{ marginTop: 0, opacity: 0.75, fontSize: 13 }}>
            Zet <strong>{ask.value ? "AAN" : "UIT"}</strong> voor deze harness.
            Alleen deze harness wordt beïnvloed; de globale flags en alle andere
            harnesses blijven staan. Actief binnen ~10 seconden.
          </p>
          <PasswordField value={pw} onChange={setPw} />
        </Modal>
      )}
    </div>
  );
}