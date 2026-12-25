"use client";
import { useState, useEffect, useCallback } from "react";
import useSWR from "swr";
import Link from "next/link";
import {
  Settings, MapPin, Wifi, ExternalLink,
  RotateCcw, Check, Bell, SendHorizontal, Play, LogIn,
  Users, UserPlus, Trash2, KeyRound, ShieldAlert, UserCheck, Clock,
} from "lucide-react";
import { clsx } from "clsx";
import { format } from "date-fns";

import { canWrite as canWriteRole } from "@/lib/roles";
import { swrFetcher, fetchFarms, API_BASE } from "@/lib/api";
import { useSettings, SETTINGS_DEFAULTS } from "@/hooks/useSettings";
import { useAuth } from "@/hooks/useAuth";
import type { Farm, HealthResponse } from "@/types";

interface NotifStatus {
  telegram_configured:       boolean;
  check_interval_minutes:    number;
  offline_alert_minutes:     number;
  temp_warn_threshold:       number;
  hum_warn_threshold:        number;
  max_spray_minutes:         number;
  min_temp_drop_after_spray: number;
  max_spray_minutes_by_farm?:    Record<string, number>;
  spray_check_interval_minutes?: number;
  min_hum_rise_after_spray?:     number;
  active_alerts:            Record<string, { since: string; minutes: number }>;
}

interface ManagedUser {
  username:     string;
  role:         string;
  farms:        string[] | null;   // null = unrestricted (sees every farm)
  created_at:   string | null;
  email:        string | null;
  display_name: string | null;
}

function farmsSummary(farms: string[] | null, allFarms: Farm[]): string {
  if (farms === null) return "All farms";
  if (farms.length === 0) return "No farms";
  return farms
    .map((id) => allFarms.find((f) => f.id === id)?.display_name ?? id)
    .join(", ");
}

/** Shared "All farms" vs "specific farms" picker — used in both the Add User
 *  form and each existing user's edit panel, so the two stay in sync. */
function FarmAccessPicker({ farms, mode, selected, onModeChange, onToggle }: {
  farms:    Farm[];
  mode:     "all" | "specific";
  selected: string[];
  onModeChange: (mode: "all" | "specific") => void;
  onToggle:     (farmId: string) => void;
}) {
  return (
    <div className="space-y-2">
      <div className="flex gap-1.5">
        {(["all", "specific"] as const).map((m) => (
          <button
            key={m} type="button" onClick={() => onModeChange(m)}
            className={clsx(
              "px-2.5 py-1 rounded-md text-[11px] font-medium border transition-colors",
              mode === m
                ? "bg-brand-green/15 text-brand-green border-brand-green/40"
                : "bg-surface-hover border-surface-bright text-slate-400 hover:text-slate-200",
            )}
          >
            {m === "all" ? "All farms" : "Specific farms"}
          </button>
        ))}
      </div>
      {mode === "specific" && (
        <div className="flex flex-wrap gap-3 pt-1">
          {farms.map((f) => (
            <label key={f.id} className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={selected.includes(f.id)}
                onChange={() => onToggle(f.id)}
                className="accent-brand-green"
              />
              {f.display_name}
            </label>
          ))}
          {selected.length === 0 && (
            <span className="text-[11px] text-[color:var(--warn-ink)]">No farms selected — this account will see nothing.</span>
          )}
        </div>
      )}
    </div>
  );
}

const JSON_HEADERS: HeadersInit = { "Content-Type": "application/json" };

function Section({ title, icon: Icon, children, className }: {
  title: string; icon: React.ElementType; children: React.ReactNode; className?: string;
}) {
  return (
    <section className={clsx("bg-surface-card border border-surface-border rounded-xl p-4 flex flex-col h-full", className)}>
      <h2 className="flex items-center gap-2 text-xs font-semibold text-slate-400 uppercase tracking-wider mb-5 shrink-0">
        <Icon size={13} />
        {title}
      </h2>
      <div className="flex flex-col flex-1">{children}</div>
    </section>
  );
}

function NumField({ label, value, unit, min, max, onChange }: {
  label: string; value: number; unit: string;
  min: number; max: number;
  onChange: (v: number) => void;
}) {
  return (
    <div className="flex items-center justify-between py-3 border-b border-surface-border last:border-0">
      <span className="text-sm text-slate-300">{label}</span>
      <div className="flex items-center gap-2">
        <input
          type="number" value={value} min={min} max={max} step={0.5}
          onChange={(e) => onChange(Math.max(min, Math.min(max, Number(e.target.value))))}
          className="w-20 text-right bg-surface-hover border border-surface-bright text-slate-200 text-sm font-mono-num rounded-md px-2 py-1 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
        />
        <span className="text-xs text-slate-500 w-6">{unit}</span>
      </div>
    </div>
  );
}

function InfoRow({ label, value, mono = false, isLink = false }: {
  label: string; value: string; mono?: boolean; isLink?: boolean;
}) {
  return (
    <div className="flex items-center justify-between py-3 border-b border-surface-border last:border-0">
      <span className="text-sm text-slate-500">{label}</span>
      {isLink ? (
        <a
          href={value} target="_blank" rel="noreferrer"
          className="flex items-center gap-1 text-sm text-brand-green hover:underline font-mono-num"
        >
          {value} <ExternalLink size={11} />
        </a>
      ) : (
        <span className={clsx("text-sm text-slate-300", mono && "font-mono-num")}>{value}</span>
      )}
    </div>
  );
}

/**
 * One test per farm chat: the farm's team chat (TELEGRAM_CHAT_<FARM>, or the
 * shared chat when unset) and its owner chat (TELEGRAM_OWNER_CHAT_<FARM>, in
 * Khmer). So each chat id can be checked the moment it is added.
 */
function FarmChatTests({ farms, canWrite }: { farms: Farm[]; canWrite: boolean }) {
  const [result, setResult] = useState<Record<string, { ok: boolean; text: string } | "sending">>({});

  const test = async (farm: string, target: "team" | "owner") => {
    const k = `${farm}:${target}`;
    setResult((r) => ({ ...r, [k]: "sending" }));
    try {
      const res = await fetch(
        `${API_BASE}/api/notifications/test?farm=${farm}&target=${target}`,
        { method: "POST", credentials: "include" },
      );
      const j = await res.json();
      setResult((r) => ({ ...r, [k]: { ok: !!j.success, text: j.detail ?? (j.success ? "Sent" : "Failed") } }));
    } catch {
      setResult((r) => ({ ...r, [k]: { ok: false, text: "Could not reach the backend" } }));
    }
  };

  return (
    <div className="mt-4 pt-3 border-t border-surface-border">
      <p className="text-[11px] font-semibold uppercase tracking-widest text-slate-400 mb-2">Test each farm&apos;s chats</p>
      <div className="space-y-2">
        {farms.map((f) => (
          <div key={f.id} className="text-[12px]">
            <div className="flex flex-wrap items-center gap-2">
              <span className="w-28 shrink-0 text-slate-300">{f.display_name}</span>
              {(["team", "owner"] as const).map((t) => {
                const r = result[`${f.id}:${t}`];
                return (
                  <button
                    key={t}
                    type="button"
                    disabled={!canWrite || r === "sending"}
                    onClick={() => test(f.id, t)}
                    className="px-2.5 py-1 rounded-md border border-surface-border text-slate-300 hover:border-brand-green/40 hover:text-slate-100 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {r === "sending" ? "Sending…" : t === "team" ? "Team chat" : "Owner (Khmer)"}
                  </button>
                );
              })}
            </div>
            {(["team", "owner"] as const).map((t) => {
              const r = result[`${f.id}:${t}`];
              return r && r !== "sending" ? (
                <p key={t} className={clsx("mt-1 ml-[7.5rem] text-[11px]",
                  r.ok ? "text-brand-green" : "text-[color:var(--warn-ink)]")}>
                  {t === "team" ? "Team" : "Owner"}: {r.text}
                </p>
              ) : null;
            })}
          </div>
        ))}
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const { settings, update } = useSettings();
  const { user } = useAuth();
  const canWrite = canWriteRole(user?.role);
  const canManage = !!user && user.role === "owner";
  const [farms, setFarms] = useState<Farm[]>([]);
  const [saved, setSaved] = useState(false);
  const [tempWarn, setTempWarn] = useState(settings.tempWarn);
  const [humWarn,  setHumWarn]  = useState(settings.humWarn);
  const [defFarm,  setDefFarm]  = useState(settings.defaultFarm);

  const [userName,   setUserName]  = useState(settings.userName);
  const [testState, setTestState] = useState<"idle" | "sending" | "ok" | "fail">("idle");
  const [checkState, setCheckState] = useState<"idle" | "running" | "done">("idle");

  useEffect(() => {
    setTempWarn(settings.tempWarn);
    setHumWarn(settings.humWarn);
    setDefFarm(settings.defaultFarm);
    setUserName(settings.userName);
  }, [settings.tempWarn, settings.humWarn, settings.defaultFarm, settings.userName]);

  useEffect(() => {
    fetchFarms().then((r) => setFarms(r.farms)).catch(console.error);
  }, []);

  const { data: health } = useSWR<HealthResponse>(
    "/api/health",
    swrFetcher,
    { refreshInterval: 30_000 },
  );

  const { data: notif, mutate: reloadNotif } = useSWR<NotifStatus>(
    "/api/notifications/status",
    swrFetcher,
    { refreshInterval: 60_000 },
  );

  // ── User management (owner-only) ─────────────────────────────────────
  const { data: usersData, error: usersError, mutate: mutateUsers } = useSWR<{ users: ManagedUser[] }>(
    canManage ? "/api/users" : null,
    (path: string) =>
      fetch(`${API_BASE}${path}`, { credentials: "include" }).then((r) => {
        if (!r.ok) throw new Error(`${r.status}`);
        return r.json();
      }),
  );

  // "pending" is an approval queue; "viewer" is a settled, permanently
  // read-only account and must never appear in it. A display screen sitting in
  // the queue is one stray approval away from being able to actuate relays.
  const pendingUsers  = usersData?.users.filter((u) => u.role === "pending") ?? [];
  const approvedUsers = usersData?.users.filter((u) => u.role !== "pending") ?? [];

  const [newUsername, setNewUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRole,     setNewRole]     = useState("developer");
  const [newFarmsMode, setNewFarmsMode] = useState<"all" | "specific">("all");
  const [newFarmsSelected, setNewFarmsSelected] = useState<string[]>([]);
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating,    setCreating]    = useState(false);

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreating(true);
    setCreateError(null);
    try {
      const res = await fetch(`${API_BASE}/api/users`, {
        method:      "POST",
        headers:     JSON_HEADERS,
        credentials: "include",
        body:        JSON.stringify({
          username: newUsername,
          password: newPassword,
          role:     newRole,
          farms:    newFarmsMode === "all" ? null : newFarmsSelected,
        }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error(body?.detail ?? `Failed (${res.status})`);
      }
      setNewUsername("");
      setNewPassword("");
      setNewRole("developer");
      setNewFarmsMode("all");
      setNewFarmsSelected([]);
      mutateUsers();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Failed to create user");
    } finally {
      setCreating(false);
    }
  };

  const handleUserRoleChange = useCallback(async (username: string, role: string) => {
    await fetch(`${API_BASE}/api/users/${encodeURIComponent(username)}`, {
      method:      "PATCH",
      headers:     JSON_HEADERS,
      credentials: "include",
      body:        JSON.stringify({ role }),
    });
    mutateUsers();
  }, [mutateUsers]);

  const handleUserFarmsChange = useCallback(async (username: string, farms: string[] | null) => {
    await fetch(`${API_BASE}/api/users/${encodeURIComponent(username)}`, {
      method:      "PATCH",
      headers:     JSON_HEADERS,
      credentials: "include",
      body:        JSON.stringify({ farms }),
    });
    mutateUsers();
  }, [mutateUsers]);

  const handleDeleteUser = useCallback(async (username: string) => {
    if (!confirm(`Delete user "${username}"? This can't be undone.`)) return;
    const res = await fetch(`${API_BASE}/api/users/${encodeURIComponent(username)}`, {
      method:      "DELETE",
      credentials: "include",
    });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      alert(body?.detail ?? `Failed to delete (${res.status})`);
    }
    mutateUsers();
  }, [mutateUsers]);

  const [resetTarget, setResetTarget] = useState<string | null>(null);
  const [resetPassword, setResetPassword] = useState("");
  const [resetError, setResetError] = useState<string | null>(null);

  const [farmsEditTarget,   setFarmsEditTarget]   = useState<string | null>(null);
  const [farmsEditMode,     setFarmsEditMode]     = useState<"all" | "specific">("all");
  const [farmsEditSelected, setFarmsEditSelected] = useState<string[]>([]);
  const [farmsSaving,       setFarmsSaving]       = useState(false);

  const openFarmsEditor = (u: ManagedUser) => {
    setFarmsEditTarget(u.username);
    setFarmsEditMode(u.farms === null ? "all" : "specific");
    setFarmsEditSelected(u.farms ?? []);
  };

  const handleSaveFarms = async () => {
    if (!farmsEditTarget) return;
    setFarmsSaving(true);
    await handleUserFarmsChange(farmsEditTarget, farmsEditMode === "all" ? null : farmsEditSelected);
    setFarmsSaving(false);
    setFarmsEditTarget(null);
  };

  const handleResetUserPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!resetTarget) return;
    const res = await fetch(`${API_BASE}/api/users/${encodeURIComponent(resetTarget)}`, {
      method:      "PATCH",
      headers:     JSON_HEADERS,
      credentials: "include",
      body:        JSON.stringify({ password: resetPassword }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      setResetError(body?.detail ?? `Failed (${res.status})`);
      return;
    }
    setResetTarget(null);
    setResetPassword("");
    setResetError(null);
  };

  const handleTestTelegram = async () => {
    setTestState("sending");
    try {
      const r = await fetch(`${API_BASE}/api/notifications/test`, { method: "POST", credentials: "include" });
      const j = await r.json();
      setTestState(j.success ? "ok" : "fail");
    } catch {
      setTestState("fail");
    }
    setTimeout(() => setTestState("idle"), 4000);
  };

  const handleCheckNow = async () => {
    setCheckState("running");
    try {
      await fetch(`${API_BASE}/api/notifications/check-now`, { method: "POST", credentials: "include" });
      await reloadNotif();
    } catch { /* ignore */ }
    setCheckState("done");
    setTimeout(() => setCheckState("idle"), 3000);
  };

  const handleSave = () => {
    update({ tempWarn, humWarn, defaultFarm: defFarm, userName });
    setSaved(true);
    setTimeout(() => setSaved(false), 2500);
  };

  const handleReset = () => {
    setTempWarn(SETTINGS_DEFAULTS.tempWarn);
    setHumWarn(SETTINGS_DEFAULTS.humWarn);
    setDefFarm(SETTINGS_DEFAULTS.defaultFarm);
    setUserName(SETTINGS_DEFAULTS.userName);
  };

  return (
    <div className="flex flex-col h-screen overflow-hidden">
      <header className="flex items-center justify-between px-5 py-3.5 bg-surface-card border-b border-surface-border shrink-0">
        <div className="flex items-center gap-2">
          <Settings size={16} className="text-slate-400" />
          <h1 className="text-sm font-semibold text-slate-200">Settings</h1>
        </div>
        {/* The offline step avoids bg-slate-800: globals.css remaps slate-*
            text per theme but not slate-* backgrounds, so that pairing put
            light-mode text on a dark-mode background and washed the label
            out. An amber tint reads correctly in both themes. */}
        <span className={clsx(
          "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium",
          health ? "bg-brand-green/10 text-brand-green" : "bg-amber-500/10 text-[color:var(--warn-ink)]",
        )}>
          <span className={clsx(
            "w-1.5 h-1.5 rounded-full",
            health ? "bg-brand-green animate-pulse" : "bg-amber-500 animate-pulse",
          )} />
          {health ? "Backend online" : "Connecting…"}
        </span>
      </header>

      <main className="flex-1 overflow-y-auto p-5">
        {/* 4 sections as direct grid children — CSS equalises each row's height */}
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">

          {/* ── Row 1 col 1: Alert Thresholds ─────────────────── */}
          <Section title="Alert Thresholds" icon={Settings}>
            <NumField label="Temperature warning" value={tempWarn} unit="°C" min={15} max={50} onChange={setTempWarn} />
            <NumField label="Humidity warning"    value={humWarn}  unit="%" min={30} max={100} onChange={setHumWarn} />

            <div className="flex items-center justify-between py-3 border-b border-surface-border">
              <span className="text-sm text-slate-300">Display name</span>
              <input
                type="text"
                value={userName}
                onChange={(e) => setUserName(e.target.value)}
                placeholder="ME Team"
                maxLength={32}
                className="w-40 text-right bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-2 py-1 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
              />
            </div>

            <div className="flex items-center justify-between py-3 border-b border-surface-border">
              <span className="text-sm text-slate-300">Default farm</span>
              <select
                value={defFarm}
                onChange={(e) => setDefFarm(e.target.value)}
                className="bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-3 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
              >
                {farms.length === 0 && <option value={defFarm}>{defFarm}</option>}
                {farms.map((f) => (
                  <option key={f.id} value={f.id}>{f.display_name}</option>
                ))}
              </select>
            </div>

            <p className="text-[11px] text-slate-600 mt-auto pt-4">
              Settings are stored in browser localStorage and take effect immediately after saving.
            </p>

            <div className="flex items-center gap-3 pt-4">
              {canWrite ? (
                <button
                  onClick={handleSave}
                  className={clsx(
                    "flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all",
                    saved
                      ? "bg-brand-green/20 text-brand-green border border-brand-green/30"
                      : "bg-brand-green text-black hover:bg-brand-green/90",
                  )}
                >
                  {saved && <Check size={14} />}
                  {saved ? "Saved!" : "Save Settings"}
                </button>
              ) : user ? (
                <p className="flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium text-[color:var(--warn-ink)] bg-amber-500/10 border border-amber-500/30">
                  Awaiting owner approval
                </p>
              ) : (
                <Link
                  href="/login?redirect=/settings"
                  className="flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium text-slate-400 hover:text-slate-200 border border-surface-border hover:border-brand-green/40 transition-colors"
                >
                  <LogIn size={14} /> Log in to save
                </Link>
              )}
              <button
                onClick={handleReset}
                className="flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium text-slate-400 hover:text-slate-200 border border-surface-border hover:border-surface-bright transition-colors"
              >
                <RotateCcw size={13} /> Reset to Defaults
              </button>
            </div>
          </Section>

          {/* ── Row 1 col 2: Notifications ────────────────────── */}
          <Section title="Notifications" icon={Bell}>
            <div className="flex items-center justify-between py-3 border-b border-surface-border">
              <span className="text-sm text-slate-300">Telegram</span>
              <span className={clsx(
                "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium",
                notif?.telegram_configured
                  ? "bg-brand-green/10 text-brand-green"
                  : "bg-amber-500/10 text-[color:var(--warn-ink)]",
              )}>
                <span className={clsx(
                  "w-1.5 h-1.5 rounded-full",
                  notif?.telegram_configured ? "bg-brand-green" : "bg-amber-400",
                )} />
                {notif?.telegram_configured ? "Configured" : "Not configured"}
              </span>
            </div>

            {!notif?.telegram_configured && (
              <div className="mt-3 p-3 bg-amber-500/5 border border-amber-500/20 rounded-lg text-[11px] text-[color:var(--warn-ink)] space-y-1">
                <p className="font-semibold">Setup required:</p>
                <ol className="list-decimal list-inside space-y-0.5">
                  <li>Open Telegram → search <span className="font-mono-num">@BotFather</span> → /newbot</li>
                  <li>Copy the token → add to <span className="font-mono-num">backend/.env</span> as <span className="font-mono-num">TELEGRAM_BOT_TOKEN</span></li>
                  <li>Message your bot, then visit <span className="font-mono-num">getUpdates</span> to find your chat ID → <span className="font-mono-num">TELEGRAM_CHAT_ID</span></li>
                  <li>Restart the backend</li>
                </ol>
              </div>
            )}

            {notif && (
              <>
                <InfoRow label="Check interval"        value={`${notif.check_interval_minutes} min`}    mono />
                <InfoRow label="Offline alert after"   value={`${notif.offline_alert_minutes} min`}     mono />
                <InfoRow label="Max spray duration"    value={`${notif.max_spray_minutes} min`}         mono />
                {Object.entries(notif.max_spray_minutes_by_farm ?? {}).map(([farm, min]) => (
                  <InfoRow key={farm}
                    label={`Max spray, ${farms.find((f) => f.id === farm)?.display_name ?? farm}`}
                    value={`${min} min, checked every ${notif.spray_check_interval_minutes ?? 1} min`} mono />
                ))}
                <InfoRow label="Min temp drop (spray)" value={`${notif.min_temp_drop_after_spray} °C`}  mono />
                {notif.min_hum_rise_after_spray != null && (
                  <InfoRow label="…or humidity rise"   value={`${notif.min_hum_rise_after_spray} %`}     mono />
                )}
              </>
            )}

            {notif && Object.keys(notif.active_alerts).length > 0 && (
              <div className="mt-3 p-3 bg-red-500/5 border border-red-500/20 rounded-lg">
                <p className="text-[11px] font-semibold text-[color:var(--danger-ink)] mb-2">Currently active</p>
                <div className="space-y-1">
                  {Object.entries(notif.active_alerts).map(([key, info]) => (
                    <div key={key} className="flex items-center justify-between py-0.5 text-[11px]">
                      <span className="text-[color:var(--danger-ink)] font-mono-num">{key}</span>
                      <span className="text-[color:var(--danger-ink)] font-mono-num">{info.minutes} min</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {notif && Object.keys(notif.active_alerts).length === 0 && (
              <p className="text-[11px] text-slate-600 mt-3">No active alerts — all conditions normal.</p>
            )}

            {notif?.telegram_configured && farms.length > 0 && (
              <FarmChatTests farms={farms} canWrite={canWrite} />
            )}

            <div className="flex items-center gap-3 mt-auto pt-4">
              <button
                onClick={handleTestTelegram}
                disabled={!canWrite || !notif?.telegram_configured || testState === "sending"}
                title={!canWrite ? "Requires an approved owner/developer account" : undefined}
                className={clsx(
                  "flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-all border",
                  !canWrite || !notif?.telegram_configured
                    ? "opacity-40 cursor-not-allowed border-surface-border text-slate-500"
                    : testState === "ok"
                    ? "border-brand-green/30 bg-brand-green/10 text-brand-green"
                    : testState === "fail"
                    ? "border-red-500/30 bg-red-500/10 text-[color:var(--danger-ink)]"
                    : "border-surface-bright text-slate-300 hover:text-slate-100 hover:border-brand-green/40",
                )}
              >
                <SendHorizontal size={14} />
                {testState === "sending" ? "Sending…"
                  : testState === "ok"   ? "Sent!"
                  : testState === "fail" ? "Failed"
                  : "Send Test Message"}
              </button>
              <button
                onClick={handleCheckNow}
                disabled={!canWrite || checkState === "running"}
                title={!canWrite ? "Requires an approved owner/developer account" : undefined}
                className={clsx(
                  "flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-all border",
                  !canWrite
                    ? "opacity-40 cursor-not-allowed border-surface-border text-slate-500"
                    : checkState === "done"
                    ? "border-brand-green/30 bg-brand-green/10 text-brand-green"
                    : "border-surface-bright text-slate-300 hover:text-slate-100 hover:border-brand-green/40",
                )}
              >
                <Play size={14} />
                {checkState === "running" ? "Checking…" : checkState === "done" ? "Done!" : "Run Check Now"}
              </button>
            </div>
          </Section>

          {/* ── Row 2 col 1: Farm Configuration ───────────────── */}
          <Section title="Farm Configuration" icon={MapPin}>
            {farms.length === 0 ? (
              <div className="space-y-2">
                {[1, 2].map((i) => <div key={i} className="h-14 bg-surface-hover animate-pulse rounded-lg" />)}
              </div>
            ) : (
              <div className="space-y-3">
                {farms.map((farm) => (
                  <div key={farm.id} className="flex items-center gap-4 p-3.5 bg-surface-hover rounded-lg border border-surface-border">
                    <div className="w-2 h-2 rounded-full bg-brand-green shrink-0" />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-slate-200 font-medium">{farm.display_name}</p>
                      <p className="text-xs text-slate-500 mt-0.5">
                        {farm.location} · <span className="font-mono-num">{farm.measurement}</span>
                      </p>
                    </div>
                    <span className="text-xs text-slate-600 font-mono-num shrink-0">{farm.id}</span>
                  </div>
                ))}
              </div>
            )}
            <p className="text-[11px] text-slate-600 mt-auto pt-4">
              To add farms, update <code className="bg-surface-bright px-1 rounded text-slate-200">config.py → FARMS</code>.
            </p>
          </Section>

          {/* ── Row 2 col 2: API & Connection ─────────────────── */}
          <Section title="API & Connection" icon={Wifi}>
            <InfoRow label="Backend URL"             value={API_BASE} mono />
            <InfoRow label="API docs (Swagger)"      value={`${API_BASE}/docs`} isLink />
            <InfoRow label="InfluxDB status"         value={health?.influxdb ?? "—"} />
            <InfoRow label="Backend status"          value={health?.status ?? "—"} />
            <InfoRow label="Live data refresh"       value="15 s" mono />
            <InfoRow label="History / stats refresh" value="30 s" mono />
            <p className="text-[11px] text-slate-600 mt-auto pt-4">
              Alert thresholds are set in <code className="bg-surface-bright px-1 rounded text-slate-200">backend/.env</code> or fall back to config.py defaults.
            </p>
          </Section>

          {/* ── Row 3: User Management (owner-only) ───────────── */}
          {canManage && (
            <Section title="User Management" icon={Users} className="xl:col-span-2">
              <div className="space-y-5">

                {/* Add user */}
                <div>
                  <h3 className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-3">
                    <UserPlus size={12} /> Add User
                  </h3>
                  <form onSubmit={handleCreateUser} className="flex flex-wrap items-end gap-3">
                    <div className="space-y-1">
                      <label className="text-[11px] text-slate-500">Username</label>
                      <input
                        type="text" required value={newUsername}
                        onChange={(e) => setNewUsername(e.target.value)}
                        className="w-40 bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-2.5 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
                      />
                    </div>
                    <div className="space-y-1">
                      <label className="text-[11px] text-slate-500">Password</label>
                      <input
                        type="password" required minLength={8} value={newPassword}
                        onChange={(e) => setNewPassword(e.target.value)}
                        className="w-40 bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-2.5 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
                      />
                    </div>
                    <div className="space-y-1">
                      <label className="text-[11px] text-slate-500">Role</label>
                      <select
                        value={newRole} onChange={(e) => setNewRole(e.target.value)}
                        className="bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-2.5 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
                      >
                        <option value="developer">Developer</option>
                        <option value="owner">Owner</option>
                        <option value="viewer">Viewer (display screen — read only)</option>
                      </select>
                    </div>
                    <button
                      type="submit"
                      disabled={creating}
                      className="px-4 py-1.5 rounded-md text-sm font-medium bg-brand-green text-black hover:bg-brand-green/90 disabled:opacity-50"
                    >
                      {creating ? "Adding…" : "Add User"}
                    </button>

                    <div className="w-full space-y-1 pt-1">
                      <label className="text-[11px] text-slate-500">Farm access</label>
                      <FarmAccessPicker
                        farms={farms}
                        mode={newFarmsMode}
                        selected={newFarmsSelected}
                        onModeChange={setNewFarmsMode}
                        onToggle={(id) => setNewFarmsSelected((prev) =>
                          prev.includes(id) ? prev.filter((f) => f !== id) : [...prev, id])}
                      />
                    </div>
                  </form>
                  {createError && (
                    <p className="flex items-center gap-1.5 text-xs text-red-400 mt-3">
                      <ShieldAlert size={13} /> {createError}
                    </p>
                  )}
                </div>

                {usersError && <p className="text-xs text-[color:var(--danger-ink)]">Could not load users.</p>}
                {!usersData && !usersError && <p className="text-xs text-slate-500">Loading users…</p>}

                {/* Pending approval */}
                {pendingUsers.length > 0 && (
                  <div className="bg-amber-500/5 border border-amber-500/30 rounded-lg p-4">
                    <h3 className="flex items-center gap-2 text-[11px] font-semibold text-amber-500 uppercase tracking-wider mb-3">
                      <Clock size={12} /> Pending Approval ({pendingUsers.length})
                    </h3>
                    <div className="space-y-2">
                      {pendingUsers.map((u) => (
                        <div key={u.username} className="flex flex-wrap items-center gap-3 py-2.5 border-b border-amber-500/20 last:border-0">
                          <div className="min-w-[12rem] flex-1">
                            <p className="text-sm text-slate-200 font-medium">{u.display_name || u.username}</p>
                            <p className="text-[11px] text-slate-500">
                              @{u.username}{u.email ? `  ·  ${u.email}` : ""}
                              {u.created_at ? `  ·  requested ${format(new Date(u.created_at), "MMM d, yyyy")}` : ""}
                            </p>
                          </div>
                          <button
                            onClick={() => openFarmsEditor(u)}
                            title="Edit farm access"
                            className={clsx(
                              "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium border transition-colors max-w-[13rem]",
                              // Unrestricted is the concerning state for a not-yet-reviewed
                              // account — "No farms" is the correct, safe default here.
                              u.farms === null
                                ? "border-amber-500/40 text-[color:var(--warn-ink)] bg-amber-500/5"
                                : "border-surface-bright text-slate-400 hover:text-slate-200 hover:bg-surface-hover",
                            )}
                          >
                            <MapPin size={12} className="shrink-0" />
                            <span className="truncate">{farmsSummary(u.farms, farms)}</span>
                          </button>
                          <button
                            onClick={() => handleUserRoleChange(u.username, "developer")}
                            className="flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-brand-green text-black hover:bg-brand-green/90"
                          >
                            <UserCheck size={13} /> Approve as Developer
                          </button>
                          <button
                            onClick={() => handleUserRoleChange(u.username, "owner")}
                            className="px-3 py-1.5 rounded-md text-xs font-medium text-slate-300 border border-surface-bright hover:bg-surface-hover"
                          >
                            Approve as Owner
                          </button>
                          <button
                            onClick={() => handleDeleteUser(u.username)}
                            title="Reject / delete"
                            className="p-1.5 rounded-md text-slate-400 hover:text-red-400 hover:bg-red-500/10"
                          >
                            <Trash2 size={14} />
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Accounts */}
                {usersData && (
                  <div>
                    <h3 className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-3">
                      Accounts
                    </h3>
                    <div className="space-y-2">
                      {approvedUsers.map((u) => (
                        <div key={u.username} className="flex flex-wrap items-center gap-3 py-2.5 border-b border-surface-border last:border-0">
                          <div className="min-w-[12rem] flex-1">
                            <p className="text-sm text-slate-200 font-medium">{u.display_name || u.username}</p>
                            <p className="text-[11px] text-slate-500">
                              @{u.username}{u.email ? `  ·  ${u.email}` : ""}
                              {u.created_at ? `  ·  since ${format(new Date(u.created_at), "MMM d, yyyy")}` : ""}
                              {u.username === user?.username && "  ·  you"}
                            </p>
                          </div>
                          <select
                            value={u.role}
                            onChange={(e) => handleUserRoleChange(u.username, e.target.value)}
                            className="bg-surface-hover border border-surface-bright text-slate-200 text-xs rounded-md px-2 py-1 focus:outline-none focus:ring-1 focus:ring-brand-green/50 capitalize"
                          >
                            <option value="developer">Developer</option>
                            <option value="owner">Owner</option>
                            <option value="viewer">Viewer (display screen — read only)</option>
                            <option value="pending">Pending (suspend)</option>
                          </select>
                          <button
                            onClick={() => openFarmsEditor(u)}
                            title="Edit farm access"
                            className={clsx(
                              "flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-medium border transition-colors max-w-[13rem]",
                              u.farms !== null && u.farms.length === 0
                                ? "border-amber-500/40 text-[color:var(--warn-ink)] bg-amber-500/5"
                                : "border-surface-bright text-slate-400 hover:text-slate-200 hover:bg-surface-hover",
                            )}
                          >
                            <MapPin size={12} className="shrink-0" />
                            <span className="truncate">{farmsSummary(u.farms, farms)}</span>
                          </button>
                          <button
                            onClick={() => { setResetTarget(u.username); setResetPassword(""); setResetError(null); }}
                            title="Reset password"
                            className="p-1.5 rounded-md text-slate-400 hover:text-slate-200 hover:bg-surface-hover"
                          >
                            <KeyRound size={14} />
                          </button>
                          <button
                            onClick={() => handleDeleteUser(u.username)}
                            title="Delete user"
                            className="p-1.5 rounded-md text-slate-400 hover:text-red-400 hover:bg-red-500/10"
                          >
                            <Trash2 size={14} />
                          </button>
                        </div>
                      ))}
                      {approvedUsers.length === 0 && (
                        <p className="text-xs text-slate-500">No approved accounts yet.</p>
                      )}
                    </div>
                  </div>
                )}

                {/* Reset password inline panel */}
                {resetTarget && (
                  <div className="bg-brand-green/5 border border-brand-green/30 rounded-lg p-4">
                    <h3 className="text-[11px] font-semibold text-slate-300 uppercase tracking-wider mb-3">
                      Reset password — {resetTarget}
                    </h3>
                    <form onSubmit={handleResetUserPassword} className="flex items-end gap-3">
                      <div className="space-y-1">
                        <label className="text-[11px] text-slate-500">New password</label>
                        <input
                          type="password" required minLength={8} autoFocus value={resetPassword}
                          onChange={(e) => setResetPassword(e.target.value)}
                          className="w-48 bg-surface-hover border border-surface-bright text-slate-200 text-sm rounded-md px-2.5 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/50"
                        />
                      </div>
                      <button type="submit" className="px-4 py-1.5 rounded-md text-sm font-medium bg-brand-green text-black hover:bg-brand-green/90">
                        Set Password
                      </button>
                      <button
                        type="button"
                        onClick={() => { setResetTarget(null); setResetError(null); }}
                        className="px-4 py-1.5 rounded-md text-sm font-medium text-slate-400 hover:text-slate-200 border border-surface-border"
                      >
                        Cancel
                      </button>
                    </form>
                    {resetError && <p className="text-xs text-[color:var(--danger-ink)] mt-2">{resetError}</p>}
                  </div>
                )}

                {/* Farm access inline panel */}
                {farmsEditTarget && (
                  <div className="bg-brand-green/5 border border-brand-green/30 rounded-lg p-4">
                    <h3 className="text-[11px] font-semibold text-slate-300 uppercase tracking-wider mb-3">
                      Farm access — {farmsEditTarget}
                    </h3>
                    <FarmAccessPicker
                      farms={farms}
                      mode={farmsEditMode}
                      selected={farmsEditSelected}
                      onModeChange={setFarmsEditMode}
                      onToggle={(id) => setFarmsEditSelected((prev) =>
                        prev.includes(id) ? prev.filter((f) => f !== id) : [...prev, id])}
                    />
                    <div className="flex items-center gap-3 mt-3">
                      <button
                        type="button"
                        onClick={handleSaveFarms}
                        disabled={farmsSaving}
                        className="px-4 py-1.5 rounded-md text-sm font-medium bg-brand-green text-black hover:bg-brand-green/90 disabled:opacity-50"
                      >
                        {farmsSaving ? "Saving…" : "Save"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setFarmsEditTarget(null)}
                        className="px-4 py-1.5 rounded-md text-sm font-medium text-slate-400 hover:text-slate-200 border border-surface-border"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}

              </div>
            </Section>
          )}

        </div>
      </main>
    </div>
  );
}
