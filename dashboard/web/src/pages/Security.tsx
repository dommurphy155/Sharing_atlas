import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { Card, PageHead, Badge, Empty, KV, Modal, PasswordField, ago } from "../components/ui";
import { useToast } from "../components/Toast";

export default function Security() {
  const [d, setD] = useState<any>(null);
  const [err, setErr] = useState("");
  const [modal, setModal] = useState<null | "password" | "revoke">(null);
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  // 2FA enrollment flow: setup → verify → recovery codes.
  const [totp, setTotp] = useState<null | "setup" | "verify" | "codes">(null);
  const [totpSecret, setTotpSecret] = useState<any>(null);
  const [totpCode, setTotpCode] = useState("");
  const [totpPw, setTotpPw] = useState("");
  const [recovery, setRecovery] = useState<string[]>([]);
  // Audit chain on-demand verification (GET /security/audit/verify).
  const [audit, setAudit] = useState<any>(null);
  const [auditing, setAuditing] = useState(false);

  async function load() {
    try {
      setD(await api.security());
      setErr("");
    } catch (e: any) {
      setErr(e.message);
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function runAuditVerify() {
    setAuditing(true);
    try {
      setAudit(await api.auditVerify());
    } catch (e: any) {
      setAudit({ ok: false, state: "error", error: e.message });
    } finally {
      setAuditing(false);
    }
  }

  async function totpSetup() {
    setBusy(true);
    try {
      setTotpSecret(await api.totpSetup(totpPw));
      setTotp("verify");
      setTotpPw("");
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setBusy(false);
    }
  }

  async function totpVerify() {
    setBusy(true);
    try {
      const r = await api.totpVerify(totpCode, totpPw);
      setRecovery(r.recovery_codes || []);
      setTotp("codes");
      setTotpPw("");
      setTotpCode("");
      toast("2FA enabled — store your recovery codes");
      await load();
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setBusy(false);
    }
  }

  async function logoutAll() {
    try {
      await api.logoutAll();
      toast("Signed out everywhere");
      window.location.reload();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  }

  async function submit() {
    setBusy(true);
    try {
      if (modal === "password") {
        const r = await api.changePassword(cur, next);
        toast(
          `Password changed — ${r.revoked_sessions} other sessions revoked`,
        );
      } else {
        const r = await api.revokeSessions();
        toast(`Revoked ${r.revoked} session(s)`);
      }
      setModal(null);
      setCur("");
      setNext("");
      await load();
    } catch (e: any) {
      toast(e.message, "bad");
    } finally {
      setBusy(false);
    }
  }

  if (err)
    return (
      <Card>
        <Empty>{err}</Empty>
      </Card>
    );
  if (!d) return <div className="skeleton" style={{ height: 420 }} />;

  const current = d.current;
  const chainOk = d.audit_chain_ok !== false;
  const chainUnconfigured = d.audit_chain_state === "unconfigured";
  const chainAnchorInvalid = d.audit_chain_state === "anchor_invalid";

  return (
    <>
      <PageHead
        title="Security & Account"
        sub="password, sessions and the administrative audit trail"
        actions={
          <>
            <button className="btn" onClick={logoutAll}>
              Sign out everywhere
            </button>
            <button className="btn" onClick={runAuditVerify} disabled={auditing}>
              {auditing ? "Verifying…" : "Verify audit chain"}
            </button>
            <button
              className="btn"
              onClick={() => {
                setModal("revoke");
              }}
            >
              Revoke other sessions
            </button>
            <button
              className="btn btn-primary"
              onClick={() => {
                setModal("password");
                setCur("");
                setNext("");
              }}
            >
              Change password
            </button>
          </>
        }
      />

      <div className="grid grid-2">
        <Card
          title="Active sessions"
          sub={`${d.sessions.filter((s: any) => !s.revoked).length} live`}
        >
          {d.sessions.length ? (
            <table className="table">
              <thead>
                <tr>
                  <th>Session</th>
                  <th>IP</th>
                  <th>Last seen</th>
                  <th>State</th>
                </tr>
              </thead>
              <tbody>
                {d.sessions.map((s: any) => (
                  <tr key={s.id}>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {s.id.slice(0, 8)}
                      {s.id.slice(0, 8) === current && (
                        <span style={{ color: "var(--accent)", marginLeft: 6 }}>
                          this one
                        </span>
                      )}
                    </td>
                    <td
                      className="mono"
                      style={{ fontSize: 11, color: "var(--text-3)" }}
                    >
                      {s.ip || "—"}
                    </td>
                    <td style={{ color: "var(--text-3)" }}>
                      {ago(s.last_seen)}
                    </td>
                    <td>
                      <Badge tone={s.revoked ? "bad" : "ok"}>
                        {s.revoked ? "revoked" : "active"}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty>No sessions</Empty>
          )}
        </Card>

        <Card title="Account">
          <KV
            rows={[
              ["Role", "administrator"],
              ["Password hashing", "argon2id"],
              ["Session cookie", "HttpOnly · SameSite=Strict"],
              ["CSRF", "double-submit token"],
              ["Login throttle", "exponential (5→15m, 10→1h, 20→24h)"],
              ["Max sessions", "5 concurrent"],
              ["Password history", "last 5 rejected"],
              [
                "Audit chain",
                chainUnconfigured
                  ? "UNCONFIGURED"
                  : chainAnchorInvalid
                    ? "ANCHOR INVALID"
                    : chainOk
                      ? "verified ✓"
                      : "BROKEN",
              ],
              ["Setup", "closed (admin exists)"],
            ]}
          />
          {audit && (
            <div
              className={audit.ok ? "hint" : "form-error"}
              style={{ marginTop: 12 }}
            >
              {audit.ok
                ? `Audit chain verified on demand${audit.state ? ` (${audit.state})` : ""}.`
                : `Verification failed: ${audit.state || audit.error || "unknown"}`}
            </div>
          )}
          <div className="hint" style={{ marginTop: 12 }}>
            The dashboard has no default credentials. The first password set
            claims the administrator slot and setup closes permanently.
          </div>
        </Card>

        <Card
          title="Two-factor authentication"
          sub="TOTP — time-based codes from any authenticator app"
        >
          <KV
            rows={[
              [
                "Status",
                <Badge tone={d.totp_enabled ? "ok" : "warn"}>
                  {d.totp_enabled ? "enabled" : "not enabled"}
                </Badge>,
              ],
              ["Login", d.totp_enabled ? "password + 6-digit code" : "password only"],
            ]}
          />
          <div className="row" style={{ marginTop: 14 }}>
            <button
              className="btn btn-primary"
              disabled={!!d.totp_enabled}
              onClick={() => {
                setTotp("setup");
                setTotpPw("");
                setTotpCode("");
                setRecovery([]);
              }}
            >
              {d.totp_enabled ? "Already enabled" : "Enable 2FA"}
            </button>
          </div>
          <div className="hint" style={{ marginTop: 12 }}>
            Enrollment issues a secret and provisioning URI, verifies one code,
            and returns 10 single-use recovery codes. Without 2FA the password
            alone unlocks this control centre.
          </div>
        </Card>
      </div>

      <Card
        title="Audit trail"
        sub="administrative events · HMAC-chained"
        style={{ marginTop: 12 }}
      >
        {(!chainOk || chainUnconfigured) && (
          <div className="form-error" style={{ marginBottom: 12 }}>
            {chainAnchorInvalid
              ? "⚠ Audit anchor is unreadable — tail truncation cannot be ruled out. Restore data/audit_anchor.json from backup."
              : !chainOk
                ? "⚠ Audit chain integrity check FAILED — possible tampering detected."
                : "⚠ Audit chain is not configured — set DASHBOARD_AUDIT_HMAC_KEY to make the log tamper-evident."}
          </div>
        )}
        {d.audit?.length ? (
          <div className="table-wrap" style={{ maxHeight: 420 }}>
            <table className="table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Event</th>
                  <th>Actor</th>
                  <th>IP</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {d.audit.map((a: any, i: number) => (
                  <tr key={i}>
                    <td
                      className="mono"
                      style={{ fontSize: 11, color: "var(--text-3)" }}
                    >
                      {new Date(a.ts * 1000).toLocaleString()}
                    </td>
                    <td>
                      <span
                        style={{
                          textTransform: "capitalize",
                          color: a.event.includes("fail")
                            ? "var(--bad)"
                            : undefined,
                        }}
                      >
                        {a.event.replace(/_/g, " ")}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {a.actor || "—"}
                    </td>
                    <td
                      className="mono"
                      style={{ fontSize: 11, color: "var(--text-3)" }}
                    >
                      {a.ip || "—"}
                    </td>
                    <td style={{ color: "var(--text-3)", fontSize: 11 }}>
                      {a.detail || ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>No audit events yet</Empty>
        )}
      </Card>

      {modal && (
        <Modal
          title={
            modal === "password" ? "Change password" : "Revoke other sessions"
          }
          onClose={() => setModal(null)}
          actions={
            <>
              <button className="btn" onClick={() => setModal(null)}>
                Cancel
              </button>
              <button
                className="btn btn-primary"
                disabled={
                  busy ||
                  (modal === "password" ? !cur || next.length < 12 : false)
                }
                onClick={submit}
              >
                {busy ? "Working…" : modal === "password" ? "Change" : "Revoke"}
              </button>
            </>
          }
        >
          {modal === "password" ? (
            <>
              <div className="field">
                <label>Current password</label>
                <input
                  className="input"
                  type="password"
                  value={cur}
                  onChange={(e) => setCur(e.target.value)}
                  autoComplete="current-password"
                />
              </div>
              <div className="field">
                <label>New password</label>
                <input
                  className="input"
                  type="password"
                  value={next}
                  onChange={(e) => setNext(e.target.value)}
                  autoComplete="new-password"
                />
                <div className="hint">
                  12+ characters with upper, lower, number and symbol. Cannot
                  reuse last 5 passwords. Other sessions are revoked.
                </div>
              </div>
            </>
          ) : (
            <p style={{ fontSize: 12, color: "var(--text-2)" }}>
              Every session except the one you are using is revoked. You stay
              signed in.
            </p>
          )}
        </Modal>
      )}

      {totp && (
        <Modal
          title={
            totp === "setup"
              ? "Enable two-factor authentication"
              : totp === "verify"
                ? "Verify your authenticator"
                : "Recovery codes"
          }
          onClose={() => setTotp(null)}
          actions={
            totp === "setup" ? (
              <>
                <button className="btn" onClick={() => setTotp(null)}>
                  Cancel
                </button>
                <button
                  className="btn btn-primary"
                  disabled={busy || !totpPw}
                  onClick={totpSetup}
                >
                  {busy ? "Working…" : "Generate secret"}
                </button>
              </>
            ) : totp === "verify" ? (
              <>
                <button className="btn" onClick={() => setTotp("setup")}>
                  Back
                </button>
                <button
                  className="btn btn-primary"
                  disabled={busy || !totpPw || totpCode.length < 6}
                  onClick={totpVerify}
                >
                  {busy ? "Verifying…" : "Verify & enable"}
                </button>
              </>
            ) : (
              <button className="btn btn-primary" onClick={() => setTotp(null)}>
                I stored my codes
              </button>
            )
          }
        >
          {totp === "setup" && (
            <div className="field">
              <label>Confirm with your password</label>
              <input
                className="input"
                type="password"
                value={totpPw}
                onChange={(e) => setTotpPw(e.target.value)}
                autoComplete="current-password"
              />
              <div className="hint">
                Enrollment generates a TOTP secret tied to this administrator.
              </div>
            </div>
          )}

          {totp === "verify" && totpSecret && (
            <>
              <div className="field">
                <label>Provisioning URI (or add the secret manually)</label>
                <pre
                  className="mono"
                  style={{
                    fontSize: 11,
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-all",
                    background: "var(--bg)",
                    border: "1px solid var(--border-soft)",
                    borderRadius: "var(--r-1)",
                    padding: 8,
                  }}
                >
                  {totpSecret.uri}
                </pre>
              </div>
              <div className="field">
                <label>Secret</label>
                <div className="mono" style={{ fontSize: 12 }}>
                  {totpSecret.secret}
                </div>
              </div>
              <div className="field">
                <label>6-digit code from your authenticator</label>
                <input
                  className="input"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={totpCode}
                  onChange={(e) => setTotpCode(e.target.value)}
                />
              </div>
              <PasswordField
                value={totpPw}
                onChange={setTotpPw}
                label="Confirm with your password"
              />
            </>
          )}

          {totp === "codes" && (
            <>
              <p style={{ fontSize: 12, color: "var(--text-2)", marginBottom: 12 }}>
                Store these single-use recovery codes now — they are shown once.
                Each works instead of an authenticator code at sign-in.
              </p>
              <div
                className="mono"
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: 6,
                  fontSize: 12,
                }}
              >
                {recovery.map((c) => (
                  <div key={c}>{c}</div>
                ))}
              </div>
            </>
          )}
        </Modal>
      )}
    </>
  );
}
