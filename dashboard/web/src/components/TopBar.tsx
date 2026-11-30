import { useEffect, useState } from "react";
import { Menu, LogOut, Zap } from "lucide-react";
import { NAV } from "./Sidebar";
import { api } from "../lib/api";
import { Toggle } from "./ui";

export default function TopBar({
  page,
  onMenu,
}: {
  page: string;
  onMenu: () => void;
}) {
  const label = NAV.find((n) => n.id === page)?.label || page;
  const [forceDefault, setForceDefault] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    async function load() {
      try {
        const cfg = await api.config();
        setForceDefault(cfg.resolved?.force_default_model === true);
      } catch {
        // ignore
      } finally {
        setLoading(false);
      }
    }
    load();
  }, []);

  async function handleToggle(v: boolean) {
    setForceDefault(v);
    try {
      // Need admin password - prompt user
      const pw = prompt("Admin password to change Godmode:");
      if (!pw) {
        setForceDefault(!v); // revert on cancel
        return;
      }
      await api.writeEnv({ FORCE_DEFAULT_MODEL: v ? "1" : "0" }, pw);
    } catch (e: any) {
      setForceDefault(!v); // revert on error
      alert(e.message || "Failed to update");
    }
  }

  return (
    <header className="topbar">
      <button
        className="icon-btn mobile-menu"
        onClick={onMenu}
        aria-label="Menu"
      >
        <Menu size={15} />
      </button>
      <div className="crumb">
        Atlas <span style={{ opacity: 0.4 }}>/</span> <strong>{label}</strong>
      </div>
      <div className="topbar-right" style={{ display: "flex", alignItems: "center", gap: 12 }}>
        {!loading && (
          <Toggle
            checked={forceDefault}
            onChange={handleToggle}
            label="Godmode"
            sub={forceDefault ? "Force default model ON" : "Force default model OFF"}
            disabled={loading}
          />
        )}
        <button
          className="icon-btn"
          aria-label="Sign out"
          title="Sign out"
          onClick={async () => {
            try {
              await api.logout();
            } finally {
              location.reload();
            }
          }}
        >
          <LogOut size={14} />
        </button>
      </div>
    </header>
  );
}
