"use client";
/**
 * WeeklySummary — the last seven days in the few facts that decide whether
 * anyone needs to act. Sits above the Analytics statistics as their answer.
 *
 * Three layers, read top to bottom and stopping whenever satisfied:
 *   1. Needs attention — plain sentences, worst first, or "Normal week".
 *   2. Four figures   — spraying, hottest, data received, alerts; each with
 *                       last week's value beside it, no arrows to interpret.
 *   3. Day by day     — one row per day, so a bad day can be pointed at.
 *
 * Everything is counted on the server (services/weekly_summary.py).
 */
import useSWR from "swr";
import { clsx } from "clsx";
import { format, parseISO } from "date-fns";
import { AlertTriangle, CheckCircle2, CloudDrizzle, Thermometer, Wifi, Bell, CalendarRange } from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { swrFetcher } from "@/lib/api";
import { Panel } from "@/components/analytics/ui";
import FarmerMessagePreview from "@/components/analytics/FarmerMessagePreview";
import type { WeeklySummaryResponse, WeeklyTotals } from "@/types/analytics";

function minutes(min: number) {
  if (min <= 0) return "0 min";
  return min < 120 ? `${Math.round(min)} min` : `${(min / 60).toFixed(1)} h`;
}

const day = (iso: string) => format(parseISO(iso), "EEE d MMM");

function Figure({ icon: Icon, label, value, lines, last, tone }: {
  icon: LucideIcon; label: string; value: string; lines: string[]; last: string;
  tone?: "bad" | "warn";
}) {
  return (
    <div className={clsx(
      "rounded-xl px-4 py-3.5 ring-1",
      tone === "bad" ? "bg-red-500/5 ring-red-500/30"
        : tone === "warn" ? "bg-amber-500/5 ring-amber-500/30"
          : "bg-surface-hover ring-surface-border",
    )}>
      <p className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">
        <Icon size={13} /> {label}
      </p>
      <p className={clsx(
        "text-2xl font-bold font-mono-num tabular-nums mt-1.5 leading-none",
        tone === "bad" ? "text-[color:var(--danger-ink)]"
          : tone === "warn" ? "text-[color:var(--warn-ink)]" : "text-slate-100",
      )}>
        {value}
      </p>
      {lines.map((l) => <p key={l} className="text-sm text-slate-300 mt-1.5">{l}</p>)}
      <p className="text-xs text-slate-500 mt-2 pt-2 border-t border-surface-border/60">Last week: {last}</p>
    </div>
  );
}

function sprayLine(t: WeeklyTotals) {
  return `${t.sprays} spray${t.sprays === 1 ? "" : "s"} on ${t.spray_days} day${t.spray_days === 1 ? "" : "s"}`;
}

export default function WeeklySummary({ farm }: { farm: string }) {
  const { data, error, isLoading } = useSWR<WeeklySummaryResponse>(
    `/api/analytics/weekly?farm=${farm}`, swrFetcher,
    { revalidateOnFocus: false, refreshInterval: 300_000 },
  );

  const title = (
    <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 mb-4">
      <h2 className="flex items-center gap-2 text-base font-semibold text-slate-100">
        <CalendarRange size={16} className="text-slate-400" /> Weekly Summary
      </h2>
      {data && (
        <p className="text-xs text-slate-500">
          Last 7 days · {day(data.start)} – {day(data.end)}
          {data.end === data.today && " (today so far)"}
        </p>
      )}
    </div>
  );

  if (error) return (
    <Panel className="p-5">{title}
      <p className="text-sm text-slate-400">Could not load the weekly summary.</p>
    </Panel>
  );
  if (isLoading || !data) return (
    <Panel className="p-5">{title}
      <div className="space-y-3">
        <div className="h-12 rounded-lg bg-surface-hover animate-pulse" />
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          {[0, 1, 2, 3].map((i) => <div key={i} className="h-36 rounded-xl bg-surface-hover animate-pulse" />)}
        </div>
      </div>
    </Panel>
  );

  const t = data.this_week;
  const p = data.last_week;
  const hot = data.hot_above_c;

  return (
    <Panel className="p-5">
      {title}

      {/* 1. Needs attention */}
      {data.attention.length ? (
        <ul className="space-y-2 mb-5">
          {data.attention.map((a) => (
            <li
              key={a.text}
              className={clsx(
                "flex items-start gap-2.5 rounded-lg px-3.5 py-2.5 text-sm border",
                a.level === "critical"
                  ? "bg-red-500/10 border-red-500/30 text-[color:var(--danger-ink)]"
                  : "bg-amber-500/10 border-amber-500/30 text-[color:var(--warn-ink)]",
              )}
            >
              <AlertTriangle size={16} className="shrink-0 mt-0.5" />
              <span>{a.text}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="flex items-center gap-2.5 rounded-lg px-3.5 py-2.5 mb-5 text-sm border bg-brand-green/10 border-brand-green/30 text-brand-green">
          <CheckCircle2 size={16} className="shrink-0" />
          Normal week. {sprayLine(t)}, data every day, no critical alerts.
        </p>
      )}

      {/* 2. Four figures */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mb-6">
        <Figure
          icon={CloudDrizzle} label="Spraying"
          value={`${t.sprays} spray${t.sprays === 1 ? "" : "s"}`}
          tone={t.hot_days_no_spray >= 2 ? "bad" : t.hot_days_no_spray ? "warn" : undefined}
          lines={[
            `On ${t.spray_days} of 7 days · ${minutes(t.spray_minutes)} in total`
              + (t.water_liters ? ` · ~${Math.round(t.water_liters).toLocaleString()} L` : ""),
            ...(t.sprays === 0 && data.last_spray
              ? [`Last spray ${day(data.last_spray)}`] : []),
          ]}
          last={`${sprayLine(p)} · ${minutes(p.spray_minutes)}`}
        />
        <Figure
          icon={Thermometer} label="Hottest"
          value={t.peak_temp != null ? `${t.peak_temp.toFixed(1)} °C` : "—"}
          lines={[
            ...(t.peak_date ? [`${day(t.peak_date)}, ${t.peak_at}`] : ["No readings"]),
            ...(hot != null ? [`Above ${hot.toFixed(1)} °C on ${t.hot_days} day${t.hot_days === 1 ? "" : "s"}`] : []),
          ]}
          last={p.peak_temp != null
            ? `${p.peak_temp.toFixed(1)} °C` + (hot != null ? ` · hot on ${p.hot_days} day${p.hot_days === 1 ? "" : "s"}` : "")
            : "no readings"}
        />
        <Figure
          icon={Wifi} label="Data received"
          value={`${t.days_with_data} / 7 days`}
          tone={t.days_with_data < 7 || t.short_days ? "warn" : undefined}
          lines={[
            t.days_with_data ? `About ${t.data_hours_avg} h a day` : "Nothing received",
            ...(t.short_days ? [`${t.short_days} short day${t.short_days === 1 ? "" : "s"} (under 4 h)`] : []),
          ]}
          last={`${p.days_with_data} / 7 days · ${p.data_hours_avg} h a day`}
        />
        <Figure
          icon={Bell} label="New alerts"
          value={`${t.critical_alerts} critical`}
          tone={t.critical_alerts ? "bad" : undefined}
          lines={[`${t.warning_alerts} warning${t.warning_alerts === 1 ? "" : "s"}`]}
          last={`${p.critical_alerts} critical · ${p.warning_alerts} warnings`}
        />
      </div>

      {/* 3. Day by day */}
      <h3 className="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-2">Day by day</h3>
      <div className="overflow-x-auto -mx-1 px-1">
        <table className="w-full text-sm border-separate border-spacing-0">
          <thead>
            <tr className="text-left text-xs uppercase tracking-wider text-slate-400">
              {["Day", "Data received", "Peak temp", "Humidity", "Spraying", "Alerts"].map((h, i) => (
                <th key={h} className={clsx(
                  "py-2 pr-4 font-semibold border-b border-surface-border whitespace-nowrap",
                  i >= 2 && "text-right", i === 5 && "pr-0",
                )}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.days.map((d) => {
              const isToday = d.date === data.today;
              const short = !isToday && d.data_minutes > 0 && d.data_minutes < 240;
              return (
                <tr key={d.date} className={clsx(d.hot_no_spray && "bg-red-500/5")}>
                  <td className="py-2.5 pr-4 border-b border-surface-border/40 whitespace-nowrap text-slate-300">
                    {isToday ? "Today (so far)" : day(d.date)}
                  </td>
                  <td className={clsx(
                    "py-2.5 pr-4 border-b border-surface-border/40 whitespace-nowrap font-mono-num",
                    d.data_minutes === 0 || short ? "text-[color:var(--warn-ink)]" : "text-slate-300",
                  )}>
                    {d.data_minutes === 0 ? "No data"
                      : `${d.data_from}–${d.data_to} · ${minutes(d.data_minutes)}`}
                  </td>
                  <td className={clsx(
                    "py-2.5 pr-4 border-b border-surface-border/40 text-right font-mono-num tabular-nums whitespace-nowrap",
                    d.hot ? "text-[color:var(--warn-ink)] font-semibold" : "text-slate-100",
                  )}>
                    {d.peak_temp != null ? <>{d.peak_temp.toFixed(1)} °C <span className="text-slate-500 font-normal">{d.peak_at}</span></> : "—"}
                  </td>
                  <td className="py-2.5 pr-4 border-b border-surface-border/40 text-right font-mono-num tabular-nums whitespace-nowrap text-slate-300">
                    {d.hum_min != null ? `${d.hum_min}–${d.hum_max} %` : "—"}
                  </td>
                  <td className={clsx(
                    "py-2.5 pr-4 border-b border-surface-border/40 text-right font-mono-num tabular-nums whitespace-nowrap",
                    d.hot_no_spray ? "text-[color:var(--danger-ink)] font-semibold" : "text-slate-300",
                  )}>
                    {d.sprays ? `${d.sprays}× · ${minutes(d.spray_minutes)}`
                      : d.hot_no_spray ? "None, while hot" : d.data_minutes ? "None" : "—"}
                  </td>
                  <td className="py-2.5 border-b border-surface-border/40 text-right font-mono-num tabular-nums whitespace-nowrap">
                    {d.critical_alerts + d.warning_alerts === 0 ? <span className="text-slate-500">—</span> : (
                      <>
                        {d.critical_alerts > 0 && <span className="text-[color:var(--danger-ink)] font-semibold">{d.critical_alerts} critical</span>}
                        {d.critical_alerts > 0 && d.warning_alerts > 0 && <span className="text-slate-500"> · </span>}
                        {d.warning_alerts > 0 && <span className="text-slate-300">{d.warning_alerts} warning{d.warning_alerts === 1 ? "" : "s"}</span>}
                      </>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {hot != null && (
        <p className="text-xs text-slate-500 mt-3">
          A day counts as hot when its peak goes above {hot.toFixed(1)} °C, the same line the
          &ldquo;hot but not spraying&rdquo; alarm uses
          {data.hot_source === "config"
            ? ". That line is an estimate until the farm's real spray setpoint is confirmed."
            : ": the pump's setpoint plus a small margin."}
        </p>
      )}

      <FarmerMessagePreview farm={farm} />
    </Panel>
  );
}
