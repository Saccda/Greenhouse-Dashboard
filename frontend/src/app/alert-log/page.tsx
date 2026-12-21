"use client";
import { useState, useEffect } from "react";
import useSWR from "swr";
import { Bell, Filter, RefreshCw, Download, Thermometer, Droplets, Droplet, Lock, WifiOff, Flame } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { clsx } from "clsx";
import { format, parseISO } from "date-fns";

import { API_BASE, swrFetcher } from "@/lib/api";
import KPICard from "@/components/ui/KPICard";
import MultiSelect from "@/components/ui/MultiSelect";
import { useFarmSelection } from "@/hooks/useFarmSelection";

// ── Types ─────────────────────────────────────────────────────────────────

interface AlertRow {
  id:           number;
  farm_id:      string;
  alert_type:   string;
  event:        string;
  sensor_value: number | null;
  threshold:    number | null;
  duration_min: number | null;
  gap_minutes:  number | null;   // offline gap excluded from duration_min; null = exact
  message:      string;
  created_at:   string;
}

interface LogResponse   { logs: AlertRow[]; count: number }
interface SummaryItem   { alert_type: string; event: string; count: number }
interface DurationItem  { alert_type: string; avg_min: number; resolved_count: number }
interface SummaryResponse { by_type: SummaryItem[]; avg_duration: DurationItem[] }
interface SeverityCounts  { critical: number; warning: number }
type Severity = "critical" | "warning" | "";

// ── Helpers ───────────────────────────────────────────────────────────────

const TYPE_LABEL: Record<string, string> = {
  pump_lockout:      "Pump Lockout",
  pump_guard_failed: "Pump Stop Failed",
  not_spraying:      "Hot, Not Spraying",
  empty_tank:        "Empty Tank",
  long_spray:        "Long Spray",
  temperature:       "Temperature",
  humidity:          "Humidity",
  offline:           "Offline",
};

/** Mirrors alert_log_service.CRITICAL_TYPES on the backend. */
const CRITICAL_TYPES = new Set(["pump_lockout", "pump_guard_failed", "empty_tank", "not_spraying"]);

const EVENT_STYLE: Record<string, string> = {
  alert:    "bg-red-500/15 text-[color:var(--danger-ink)] border-red-500/30",
  reminder: "bg-amber-500/15 text-[color:var(--warn-ink)] border-amber-500/30",
  resolved: "bg-brand-green/15 text-brand-green border-brand-green/30",
};

const TYPE_STYLE: Record<string, string> = {
  temperature:       "text-orange-800",
  humidity:          "text-blue-800",
  empty_tank:        "text-[color:var(--danger-ink)]",
  long_spray:        "text-[color:var(--warn-ink)]",
  not_spraying:      "text-[color:var(--danger-ink)]",
  pump_lockout:      "text-[color:var(--danger-ink)]",
  pump_guard_failed: "text-[color:var(--danger-ink)]",
};

function unitFor(type: string) {
  if (type === "temperature" || type === "not_spraying") return "°C";
  if (type === "humidity")    return "%";
  return " min";
}

/** A lockout reminder on day 5 carries ~7,000 minutes; nobody reads that. */
function formatDuration(min: number) {
  if (min >= 1440) return `${(min / 1440).toFixed(1)} days`;
  if (min >= 120)  return `${(min / 60).toFixed(1)} h`;
  return `${min.toFixed(1)} min`;
}

function Badge({ text, cls }: { text: string; cls: string }) {
  return (
    <span className={clsx("inline-flex px-2 py-0.5 rounded-full text-[11px] font-medium border", cls)}>
      {text}
    </span>
  );
}

// ── Summary cards ─────────────────────────────────────────────────────────

const ALERT_ICONS: Record<string, LucideIcon> = {
  pump_lockout: Lock,
  not_spraying: Flame,
  empty_tank:   Droplet,
  temperature:  Thermometer,
  humidity:     Droplets,
  offline:      WifiOff,
};

/* Critical first, in the order a person should care: the pump held off, the
   pump silent while hot, the pump running dry. The routine three follow. */
function SummaryCards({ summary }: { summary: SummaryResponse | undefined }) {
  const types = ["pump_lockout", "not_spraying", "empty_tank", "temperature", "humidity", "offline"];

  if (!summary) return (
    <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 mb-5">
      {types.map((t) => (
        <KPICard key={t} title={TYPE_LABEL[t]} value="—" icon={ALERT_ICONS[t]} isLoading />
      ))}
    </div>
  );

  const alertCounts: Record<string, number> = {};
  summary.by_type.filter(r => r.event === "alert").forEach(r => {
    alertCounts[r.alert_type] = r.count;
  });

  const avgMap: Record<string, number> = {};
  summary.avg_duration.forEach(r => { avgMap[r.alert_type] = r.avg_min; });

  return (
    <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 mb-5">
      {types.map((t) => (
        <KPICard
          key={t}
          title={TYPE_LABEL[t]}
          value={alertCounts[t] ?? 0}
          icon={ALERT_ICONS[t]}
          subtitle={avgMap[t] != null ? `Avg ${avgMap[t].toFixed(0)} min active` : "Incidents (30 d)"}
          status={CRITICAL_TYPES.has(t) && (alertCounts[t] ?? 0) > 0 ? "danger" : undefined}
        />
      ))}
    </div>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────

export default function AlertLogPage() {
  const { farm, setFarm, farms } = useFarmSelection();
  const [days,      setDays]      = useState(7);
  // Several of each at once, e.g. Alert + Resolved to see each episode's
  // start and end without its reminders. Empty means all.
  const [typeFilter, setTypeFilter] = useState<string[]>([]);
  const [eventFilter, setEventFilter] = useState<string[]>([]);
  // Critical first: a pump lockout used to sit in this table between a
  // hundred temperature reminders a day, and nobody saw it for a month.
  const [severity, setSeverity] = useState<Severity>("critical");
  // Repeat reminders of routine alerts add nothing the first row did not say.
  // Critical reminders ("still locked, day 5") are never hidden server-side.
  const [hideReminders, setHideReminders] = useState(true);

  // Picking types is a more specific choice than a severity tab, and the two
  // combined could silently show nothing (Critical AND Temperature). So types
  // switch the tab to Everything, and a tab clears the types.
  const chooseTypes = (next: string[]) => {
    setTypeFilter(next);
    if (next.length) setSeverity("");
  };
  const chooseSeverity = (next: Severity) => {
    setSeverity(next);
    setTypeFilter([]);
  };
  // Choosing events explicitly overrides "hide repeat reminders": ticking
  // Reminder and getting none back would look broken.
  const remindersHidden = hideReminders && eventFilter.length === 0;

  // Mark all current alerts as seen the moment this page mounts
  useEffect(() => {
    localStorage.setItem("gh_last_alert_view", new Date().toISOString());
  }, []);

  const params = new URLSearchParams({ days: String(days), farm });
  if (typeFilter.length)  params.set("type",  typeFilter.join(","));
  if (eventFilter.length) params.set("event", eventFilter.join(","));
  if (severity)    params.set("severity", severity);
  if (remindersHidden) params.set("hide_reminders", "true");

  const { data, isLoading, mutate } = useSWR<LogResponse>(
    `/api/notifications/log?${params}`,
    swrFetcher,
    { refreshInterval: 60_000 },
  );

  const { data: summary } = useSWR<SummaryResponse>(
    `/api/notifications/log/summary?days=30&farm=${farm}`,
    swrFetcher,
    { refreshInterval: 300_000 },
  );

  const { data: counts } = useSWR<SeverityCounts>(
    `/api/notifications/log/severity-counts?days=${days}&farm=${farm}`,
    swrFetcher,
    { refreshInterval: 60_000 },
  );

  function handleExport() {
    window.location.href = `${API_BASE}/api/notifications/log/export?${params}`;
  }

  return (
    <div className="flex flex-col h-screen overflow-hidden">

      {/* Header */}
      <header className="flex items-center justify-between px-5 py-3.5 bg-surface-card border-b border-surface-border shrink-0">
        <div className="flex items-center gap-2">
          <Bell size={16} className="text-slate-400" />
          <h1 className="text-sm font-semibold text-slate-200">Alert Log</h1>
          {data && (
            <span className="text-[11px] text-slate-500 font-mono-num ml-1">
              {data.count} rows
            </span>
          )}
        </div>
        <button
          onClick={() => mutate()}
          className="flex items-center gap-1.5 text-xs text-slate-400 hover:text-slate-200 transition-colors"
        >
          <RefreshCw size={13} /> Refresh
        </button>
      </header>

      <main className="flex-1 overflow-y-auto p-5">

        {/* 30-day summary */}
        <SummaryCards summary={summary} />

        {/* Severity */}
        <div className="flex flex-wrap items-center gap-2 mb-3">
          {([
            ["critical", "Critical", counts?.critical],
            ["warning",  "Warnings", counts?.warning],
            ["",         "Everything", counts ? counts.critical + counts.warning : undefined],
          ] as [Severity, string, number | undefined][]).map(([value, label, n]) => (
            <button
              key={label}
              onClick={() => chooseSeverity(value)}
              className={clsx(
                "flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs border transition-colors",
                severity === value
                  ? value === "critical"
                    ? "bg-red-500/10 border-red-500/40 text-[color:var(--danger-ink)] font-semibold"
                    : "bg-brand-green/15 border-brand-green/30 text-brand-green font-semibold"
                  : "bg-surface-card border-surface-border text-slate-400 hover:text-slate-200",
              )}
            >
              {label}
              {n != null && (
                <span className={clsx(
                  "font-mono-num text-[11px]",
                  value === "critical" && n > 0 ? "text-[color:var(--danger-ink)]" : "text-slate-500",
                )}>
                  {n}
                </span>
              )}
            </button>
          ))}
          <label
            className={clsx(
              "flex items-center gap-1.5 ml-2 text-xs select-none",
              eventFilter.length ? "text-slate-600 cursor-not-allowed" : "text-slate-400 cursor-pointer",
            )}
            title={eventFilter.length ? "Your event selection decides which events are shown" : undefined}
          >
            <input
              type="checkbox"
              checked={remindersHidden}
              disabled={eventFilter.length > 0}
              onChange={(e) => setHideReminders(e.target.checked)}
              className="accent-brand-green"
            />
            Hide repeat reminders
          </label>
        </div>

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-3 mb-4">
          <div className="flex items-center gap-1.5 text-xs text-slate-500">
            <Filter size={12} /> Filters:
          </div>

          {/* Farm */}
          {farms.length > 1 && (
            <select
              value={farm}
              onChange={(e) => setFarm(e.target.value)}
              className="bg-surface-card border border-surface-border text-slate-300 text-xs rounded-lg px-3 py-1.5 focus:outline-none focus:ring-1 focus:ring-brand-green/40"
            >
              {farms.map((f) => (
                <option key={f.id} value={f.id}>{f.display_name}</option>
              ))}
            </select>
          )}

          {/* Days */}
          <div className="flex items-center gap-1 bg-surface-card border border-surface-border rounded-lg p-0.5">
            {[1, 7, 30, 90].map((d) => (
              <button
                key={d}
                onClick={() => setDays(d)}
                className={clsx(
                  "px-2.5 py-1 rounded-md text-xs transition-colors",
                  days === d
                    ? "bg-brand-green/15 text-brand-green font-medium"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                {d === 1 ? "24 h" : `${d} d`}
              </button>
            ))}
          </div>

          {/* Type — several at once, grouped like the severity tabs */}
          <MultiSelect
            options={Object.entries(TYPE_LABEL).map(([value, label]) => ({
              value, label, group: CRITICAL_TYPES.has(value) ? "Critical" : "Warnings",
            }))}
            selected={typeFilter}
            onChange={chooseTypes}
            allLabel="All types"
            noun="types"
          />

          {/* Event — several at once, e.g. Alert + Resolved */}
          <MultiSelect
            options={[
              { value: "alert",    label: "Alert (new)" },
              { value: "reminder", label: "Reminder" },
              { value: "resolved", label: "Resolved" },
            ]}
            selected={eventFilter}
            onChange={setEventFilter}
            allLabel="All events"
            noun="events"
          />

          {/* Export */}
          <button
            onClick={handleExport}
            disabled={!data?.logs.length}
            className="flex items-center gap-1.5 bg-surface-card border border-surface-border text-slate-300 text-xs rounded-lg px-3 py-1.5 hover:text-slate-100 hover:border-slate-600 transition-colors disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:text-slate-300 disabled:hover:border-surface-border ml-auto"
          >
            <Download size={13} /> Export CSV
          </button>
        </div>

        {/* Table */}
        <div className="bg-surface-card border border-surface-border rounded-xl overflow-hidden">
          {isLoading ? (
            <div className="space-y-px">
              {[...Array(8)].map((_, i) => (
                <div key={i} className="h-12 bg-surface-hover animate-pulse" />
              ))}
            </div>
          ) : !data?.logs.length ? (
            <div className="flex flex-col items-center justify-center py-16 text-slate-600">
              <Bell size={32} className="mb-3 opacity-30" />
              {severity === "critical" ? (
                <>
                  <p className="text-sm">No critical events in this period</p>
                  <p className="text-xs mt-1">The pump was never locked out, silent while hot, or running dry</p>
                </>
              ) : (
                <>
                  <p className="text-sm">No alerts in this period</p>
                  <p className="text-xs mt-1">Alerts will appear here when conditions are triggered</p>
                </>
              )}
            </div>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-surface-border text-left">
                  <th className="px-4 py-3 text-slate-500 font-medium">Time</th>
                  <th className="px-4 py-3 text-slate-500 font-medium">Farm</th>
                  <th className="px-4 py-3 text-slate-500 font-medium">Type</th>
                  <th className="px-4 py-3 text-slate-500 font-medium">Event</th>
                  <th className="px-4 py-3 text-slate-500 font-medium text-right">Value</th>
                  <th className="px-4 py-3 text-slate-500 font-medium text-right">Threshold</th>
                  <th className="px-4 py-3 text-slate-500 font-medium text-right">Duration</th>
                </tr>
              </thead>
              <tbody>
                {data.logs.map((row) => (
                  <tr
                    key={row.id}
                    className="border-b border-surface-border/50 last:border-0 hover:bg-surface-hover transition-colors"
                  >
                    <td className="px-4 py-3 font-mono-num text-slate-400 whitespace-nowrap">
                      {format(parseISO(row.created_at), "MMM d, HH:mm:ss")}
                    </td>
                    <td className="px-4 py-3 text-slate-300 capitalize">{row.farm_id}</td>
                    <td className={clsx("px-4 py-3 font-medium", TYPE_STYLE[row.alert_type])}>
                      {TYPE_LABEL[row.alert_type] ?? row.alert_type}
                    </td>
                    <td className="px-4 py-3">
                      <Badge
                        text={row.event.charAt(0).toUpperCase() + row.event.slice(1)}
                        cls={EVENT_STYLE[row.event] ?? "bg-surface-hover text-slate-300 border-surface-border"}
                      />
                    </td>
                    <td className="px-4 py-3 font-mono-num text-slate-300 text-right">
                      {row.sensor_value != null
                        ? `${row.sensor_value.toFixed(1)}${unitFor(row.alert_type)}`
                        : "—"}
                    </td>
                    <td className="px-4 py-3 font-mono-num text-slate-500 text-right">
                      {row.threshold != null
                        ? `${row.threshold.toFixed(1)}${unitFor(row.alert_type)}`
                        : "—"}
                    </td>
                    <td className="px-4 py-3 font-mono-num text-right">
                      {row.duration_min != null ? (
                        <span
                          className="text-[color:var(--warn-ink)]"
                          title={row.gap_minutes
                            ? `Approximate — excludes ${row.gap_minutes.toFixed(0)} min of connectivity gaps`
                            : "Exact duration"}
                        >
                          {row.gap_minutes ? "~" : ""}{formatDuration(row.duration_min)}
                        </span>
                      ) : (
                        <span className="text-slate-600">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

      </main>
    </div>
  );
}
