import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";
import {
  Card,
  PageHead,
  Badge,
  Empty,
  KV,
  fmt,
  secs,
  clock,
} from "../components/ui";

// Request inspector (Feature #10) — searchable history of proxied requests
// with full-body inspection and export. Reads are session-gated; the
// destructive clear requires an admin-password reauth server-side.

const PROVIDERS = ["", "openrouter", "huggingface", "nvidia"];
const HARNESSES = ["", "claude_code", "codex", "hermes", "cursor", "generic"];

function statusTone(s: number | null | undefined): "ok" | "bad" | "warn" | "muted" {
  if (s === 200) return "ok";
  if (s === null || s === undefined) return "muted";
  if (s >= 500) return "bad";
  if (s >= 400) return "warn";
  return "muted";
}

export default function Inspector() {
  const [rows, setRows] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [stats, setStats] = useState<any>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<any>(null);
  const [exporting, setExporting] = useState(false);

  // Filters
  const [provider, setProvider] = useState("");
  const [status, setStatus] = useState("");
  const [harness, setHarness] = useState("");
  const [namespace, setNamespace] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const LIMIT = 50;

  // Analytics request log (REQUEST_LOG JSONL) — second tab.
  const [tab, setTab] = useState<"requests" | "log">("requests");
  const [logRows, setLogRows] = useState<any[]>([]);
  const [logTotal, setLogTotal] = useState(0);
  const [logStats, setLogStats] = useState<any>(null);
  const [logState, setLogState] = useState(""); // "ok" | "disabled"
  const [logPath, setLogPath] = useState("");
  const [logLoading, setLogLoading] = useState(false);
  const [logProvider, setLogProvider] = useState("");
  const [logStatusFilter, setLogStatusFilter] = useState("");

  // Clear dialog
  const [clearPw, setClearPw] = useState("");
  const [clearing, setClearing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const f: any = { limit: LIMIT, offset };
      if (provider) f.provider = provider;
      if (status) f.status = Number(status);
      if (harness) f.harness = harness;
      if (namespace) f.namespace = namespace;
      if (q.trim()) f.model = q.trim();
      const [r, s] = await Promise.all([api.inspector(f), api.inspectorStats()]);
      setRows(r.items || []);
      setTotal(r.total ?? 0);
      setStats(s);
      setErr("");
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  }, [provider, status, harness, namespace, q, offset]);

  useEffect(() => {
    const t = setTimeout(load, q ? 400 : 0);
    return () => clearTimeout(t);
  }, [load]);

  const loadLog = useCallback(async () => {
    setLogLoading(true);
    try {
      const f: any = { limit: 100, offset: 0 };
      if (logProvider) f.provider = logProvider;
      if (logStatusFilter) f.status = Number(logStatusFilter);
      const r = await api.inspectorRequestLog(f);
      setLogState(r.status || "ok");
      setLogPath(r.log_path || "");
      setLogRows(r.entries || []);
      setLogTotal(r.total ?? 0);
      setLogStats(r.stats || null);
      setErr("");
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLogLoading(false);
    }
  }, [logProvider, logStatusFilter]);

  useEffect(() => {
    if (tab === "log") loadLog();
  }, [tab, loadLog]);

  async function openDetail(id: string) {
    try {
      setSelected(await api.inspectorDetail(id));
    } catch (e: any) {
      setErr(e.message);
    }
  }

  async function exportCsv() {
    setExporting(true);
    try {
      const f: any = { limit: 500, offset: 0 };
      if (provider) f.provider = provider;
      if (status) f.status = Number(status);
      if (harness) f.harness = harness;
      if (namespace) f.namespace = namespace;
      if (q.trim()) f.model = q.trim();
      const r = await api.inspector(f);
      const items: any[] = r.items || [];
      if (!items.length) return;
      const cols = [
        "request_id", "ts", "provider", "endpoint", "model", "harness",
        "namespace", "affinity_id", "key_index", "status", "latency_ms",
        "prompt_tokens", "completion_tokens", "error",
      ];
      const csv = [
        cols.join(","),
        ...items.map((r) =>
          cols
            .map((c) => {
              const v = r[c];
              const s = v === null || v === undefined ? "" : String(v);
              return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
            })
            .join(","),
        ),
      ].join("\n");
      const url = URL.createObjectURL(
        new Blob([csv], { type: "text/csv;charset=utf-8" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = `atlas-requests-${new Date().toISOString().slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setExporting(false);
    }
  }

  async function clearAll() {
    setClearing(true);
    try {
      await api.inspectorClear(clearPw);
      setClearPw("");
      setOffset(0);
      await load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setClearing(false);
    }
  }

  const pages = useMemo(
    () => Math.max(1, Math.ceil(total / LIMIT)),
    [total],
  );

  if (err)
    return (
      <Card>
        <Empty>{err}</Empty>
      </Card>
    );

  if (tab === "log")
    return (
      <RequestLogView
        rows={logRows}
        total={logTotal}
        stats={logStats}
        state={logState}
        logPath={logPath}
        loading={logLoading}
        provider={logProvider}
        setProvider={setLogProvider}
        statusFilter={logStatusFilter}
        setStatusFilter={setLogStatusFilter}
        onTab={setTab}
      />
    );

  return (
    <>
      <PageHead
        title="Request Inspector"
        sub={
          stats
            ? `${fmt(stats.total)} recorded · ${fmt(stats.ring_size)} in ring · responses ${stats.keep_responses ? "kept" : "not kept"}`
            : "loading…"
        }
      />
      <TabBar tab={tab} onTab={setTab} />

      <div className="strip">
        {[
          ["Recorded", fmt(stats?.total)],
          ["In ring", `${fmt(stats?.ring_size)}/${fmt(stats?.ring_capacity)}`],
          ["DB", stats?.db_available ? "available" : "ring only"],
          ["Clearance", clearPw ? "armed" : "read-only"],
        ].map(([l, v]) => (
          <div className="strip-item" key={l}>
            <div className="strip-label">{l}</div>
            <div className="strip-value">{v}</div>
          </div>
        ))}
      </div>

      <Card
        title="Filters"
        sub="narrow the recorded set, then open a row for full bodies"
        link={
          <div
            className="row tight"
            style={{ marginLeft: "auto", flexWrap: "wrap", gap: 6 }}
          >
            <select
              className="input"
              style={{ width: 130, padding: "3px 8px", fontSize: 12 }}
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value);
                setOffset(0);
              }}
            >
              {PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {p || "all providers"}
                </option>
              ))}
            </select>
            <select
              className="input"
              style={{ width: 120, padding: "3px 8px", fontSize: 12 }}
              value={harness}
              onChange={(e) => {
                setHarness(e.target.value);
                setOffset(0);
              }}
            >
              {HARNESSES.map((h) => (
                <option key={h} value={h}>
                  {h || "all harnesses"}
                </option>
              ))}
            </select>
            <select
              className="input"
              style={{ width: 120, padding: "3px 8px", fontSize: 12 }}
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">any status</option>
              <option value="200">200 ok</option>
              <option value="429">429 rate limit</option>
              <option value="404">404 not found</option>
              <option value="500">500 server</option>
            </select>
            <input
              className="input"
              style={{ width: 140, padding: "3px 8px", fontSize: 12 }}
              placeholder="namespace"
              value={namespace}
              onChange={(e) => {
                setNamespace(e.target.value);
                setOffset(0);
              }}
            />
            <input
              className="input"
              style={{ width: 150, padding: "3px 8px", fontSize: 12 }}
              placeholder="model contains…"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setOffset(0);
              }}
            />
            <button className="btn" onClick={exportCsv} disabled={exporting}>
              {exporting ? "…" : "Export CSV"}
            </button>
          </div>
        }
      >
        {loading && !rows.length ? (
          <div className="skeleton" style={{ height: 200 }} />
        ) : rows.length ? (
          <div className="table-wrap" style={{ maxHeight: 520 }}>
            <table className="table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Id</th>
                  <th>Provider</th>
                  <th>Model</th>
                  <th>Harness</th>
                  <th>Namespace</th>
                  <th className="num">Key</th>
                  <th className="num">Status</th>
                  <th className="num">Latency</th>
                  <th className="num">In / Out</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.request_id}
                    style={{ cursor: "pointer" }}
                    onClick={() => openDetail(r.request_id)}
                  >
                    <td className="mono" style={{ color: "var(--text-3)", fontSize: 11 }}>
                      {clock(r.ts)}
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {String(r.request_id).slice(0, 12)}
                    </td>
                    <td style={{ color: "var(--text-3)" }}>{r.provider || "—"}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {r.model || "—"}
                    </td>
                    <td style={{ color: "var(--text-3)" }}>{r.harness || "—"}</td>
                    <td style={{ color: "var(--text-3)" }}>{r.namespace || "—"}</td>
                    <td className="num">{r.key_index ?? "—"}</td>
                    <td className="num">
                      <Badge tone={statusTone(r.status)}>{r.status ?? "—"}</Badge>
                    </td>
                    <td className="num">{secs(r.latency_ms)}</td>
                    <td className="num" style={{ fontSize: 11 }}>
                      {r.prompt_tokens ?? "—"} / {r.completion_tokens ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>No recorded requests match these filters</Empty>
        )}

        {pages > 1 && (
          <div
            className="row tight"
            style={{ marginTop: 10, justifyContent: "flex-end", alignItems: "center" }}
          >
            <span style={{ fontSize: 11, color: "var(--text-3)" }}>
              page {Math.floor(offset / LIMIT) + 1} of {pages}
            </span>
            <button
              className="btn"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - LIMIT))}
            >
              Prev
            </button>
            <button
              className="btn"
              disabled={offset + LIMIT >= total}
              onClick={() => setOffset(offset + LIMIT)}
            >
              Next
            </button>
          </div>
        )}
      </Card>

      {/* DANGER ZONE — clear requires the admin password again server-side */}
      <Card title="Retention" sub="drop every recorded request" style={{ marginTop: 12 }}>
        <div className="row tight" style={{ alignItems: "center", flexWrap: "wrap", gap: 8 }}>
          <input
            className="input"
            style={{ width: 220 }}
            type="password"
            placeholder="admin password to confirm"
            value={clearPw}
            onChange={(e) => setClearPw(e.target.value)}
          />
          <button
            className="btn btn-danger"
            disabled={!clearPw || clearing}
            onClick={clearAll}
          >
            {clearing ? "Clearing…" : `Clear ${fmt(stats?.total)} records`}
          </button>
      <span style={{ fontSize: 11, color: "var(--text-3)" }}>
            Password is re-verified server-side; the DELETE is rejected without it.
          </span>
        </div>
      </Card>

      {selected && (
        <div className="modal-scrim" onClick={() => setSelected(null)}>
          <div
            className="modal"
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 860 }}
          >
            <div className="modal-title">
              Request {String(selected.request_id).slice(0, 16)}
            </div>
            <KV
              rows={[
                ["Time", new Date(selected.ts * 1000).toLocaleString()],
                ["Provider", selected.provider || "—"],
                ["Endpoint", selected.endpoint || "—"],
                ["Model", selected.model || "—"],
                ["Harness", selected.harness || "—"],
                ["Namespace", selected.namespace || "—"],
                ["Affinity", selected.affinity_id || "—"],
                ["Key index", selected.key_index ?? "—"],
                ["Status", selected.status ?? "—"],
                ["Latency", secs(selected.latency_ms)],
                [
                  "Tokens",
                  `${selected.prompt_tokens ?? "—"} in / ${selected.completion_tokens ?? "—"} out`,
                ],
                ["Replayed from", selected.replayed_from || "—"],
                ["Error", selected.error || "—"],
              ]}
            />
            {selected.request_body && (
              <Body label="Request body" text={selected.request_body} />
            )}
            {selected.response_body ? (
              <Body label="Response body" text={selected.response_body} />
            ) : (
              <div className="card-sub" style={{ marginTop: 12 }}>
                Response body not retained (enable ATLAS_INSPECTOR_KEEP_RESPONSES=1 to
                record them).
              </div>
            )}
            <div className="modal-actions">
              <button className="btn" onClick={() => setSelected(null)}>
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

function Body({ label, text }: { label: string; text: string }) {
  const [showRaw, setShowRaw] = useState(false);
  const pretty = useMemo(() => {
    if (showRaw) return text;
    try {
      return JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      return text; // not JSON — raw is the only view
    }
  }, [text, showRaw]);
  const isJson = useMemo(() => {
    try {
      JSON.parse(text);
      return true;
    } catch {
      return false;
    }
  }, [text]);
  return (
    <div style={{ marginTop: 12 }}>
      <div className="row tight" style={{ alignItems: "baseline", gap: 8 }}>
        <div className="card-sub">{label}</div>
        {isJson && (
          <button
            className="btn"
            style={{ marginLeft: "auto", fontSize: 11 }}
            onClick={() => setShowRaw((v) => !v)}
          >
            {showRaw ? "pretty print" : "show raw"}
          </button>
        )}
      </div>
      <pre
        className="mono"
        style={{
          fontSize: 11,
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
          background: "var(--bg)",
          border: "1px solid var(--border-soft)",
          borderRadius: "var(--r-1)",
          padding: 8,
          maxHeight: 300,
          overflow: "auto",
        }}
      >
        {pretty}
      </pre>
    </div>
  );
}

function TabBar({
  tab,
  onTab,
}: {
  tab: string;
  onTab: (v: "requests" | "log") => void;
}) {
  return (
    <div className="row tight" style={{ marginBottom: 12 }}>
      <button
        className={`btn btn-sm${tab === "requests" ? " btn-primary" : ""}`}
        onClick={() => onTab("requests")}
      >
        Recorded requests
      </button>
      <button
        className={`btn btn-sm${tab === "log" ? " btn-primary" : ""}`}
        onClick={() => onTab("log")}
      >
        Analytics log
      </button>
    </div>
  );
}

function RequestLogView({
  rows,
  total,
  stats,
  state,
  logPath,
  loading,
  provider,
  setProvider,
  statusFilter,
  setStatusFilter,
  onTab,
}: {
  rows: any[];
  total: number;
  stats: any;
  state: string;
  logPath: string;
  loading: boolean;
  provider: string;
  setProvider: (v: string) => void;
  statusFilter: string;
  setStatusFilter: (v: string) => void;
  onTab: (v: "requests" | "log") => void;
}) {
  const disabled = state === "disabled";
  const statusCounts: Record<string, number> = stats?.status_counts || {};
  const errorTotal = Object.entries(statusCounts)
    .filter(([k]) => Number(k) >= 400)
    .reduce((a, [, v]) => a + (v as number), 0);

  return (
    <>
      <PageHead
        title="Request Inspector — analytics log"
        sub={
          disabled
            ? "request logging is off — set REQUEST_LOG on the proxy to enable it"
            : `${fmt(total)} entries · ${logPath}`
        }
      />
      <TabBar tab="log" onTab={onTab} />

      {disabled ? (
        <Card title="Analytics log" sub="every request, logged once">
          <Empty>
            Disabled. The proxy writes one JSONL line per request when
            REQUEST_LOG is set (see proxy/.env.example). Set it, restart the
            proxy, and this tab fills in automatically.
          </Empty>
        </Card>
      ) : (
        <>
          <div className="strip">
            {[
              ["Entries", fmt(stats?.total_requests ?? total)],
              ["Errors", fmt(errorTotal)],
              ["Avg latency", stats ? secs(stats.avg_latency_ms) : "—"],
              ["p95 latency", stats ? secs(stats.p95_latency_ms) : "—"],
              ["Providers", fmt(Object.keys(stats?.by_provider || {}).length)],
            ].map(([l, v]) => (
              <div className="strip-item" key={l}>
                <div className="strip-label">{l}</div>
                <div className="strip-value">{v}</div>
              </div>
            ))}
          </div>

          <Card
            title="Log entries"
            sub="newest first · provider, model, status, latency, bytes"
            link={
              <div
                className="row tight"
                style={{ marginLeft: "auto", flexWrap: "wrap", gap: 6 }}
              >
                <select
                  className="input"
                  style={{ width: 130, padding: "3px 8px", fontSize: 12 }}
                  value={provider}
                  onChange={(e) => setProvider(e.target.value)}
                >
                  {PROVIDERS.map((p) => (
                    <option key={p} value={p}>
                      {p || "all providers"}
                    </option>
                  ))}
                </select>
                <select
                  className="input"
                  style={{ width: 120, padding: "3px 8px", fontSize: 12 }}
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                >
                  <option value="">any status</option>
                  <option value="200">200 ok</option>
                  <option value="429">429 rate limit</option>
                  <option value="404">404 not found</option>
                  <option value="500">500 server</option>
                </select>
              </div>
            }
          >
            {loading && !rows.length ? (
              <div className="skeleton" style={{ height: 200 }} />
            ) : rows.length ? (
              <div className="table-wrap" style={{ maxHeight: 520 }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Method</th>
                      <th>Endpoint</th>
                      <th>Provider</th>
                      <th>Model</th>
                      <th className="num">Status</th>
                      <th className="num">Latency</th>
                      <th className="num">Bytes</th>
                      <th>Client IP</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((e, i) => (
                      <tr key={`${e.request_id || e.timestamp}-${i}`}>
                        <td
                          className="mono"
                          style={{ color: "var(--text-3)", fontSize: 11 }}
                        >
                          {clock(e.timestamp)}
                        </td>
                        <td className="mono" style={{ fontSize: 11 }}>
                          {e.method}
                        </td>
                        <td className="mono" style={{ fontSize: 11 }}>
                          {e.endpoint}
                        </td>
                        <td style={{ color: "var(--text-3)" }}>
                          {e.provider || "—"}
                        </td>
                        <td className="mono" style={{ fontSize: 11 }}>
                          {e.model || "—"}
                        </td>
                        <td className="num">
                          <Badge tone={statusTone(e.status)}>{e.status}</Badge>
                        </td>
                        <td className="num">{secs(e.latency_ms)}</td>
                        <td className="num">{fmt(e.bytes)}</td>
                        <td
                          className="mono"
                          style={{ fontSize: 11, color: "var(--text-3)" }}
                        >
                          {e.client_ip || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>No log entries match these filters</Empty>
            )}
          </Card>
        </>
      )}
    </>
  );
}