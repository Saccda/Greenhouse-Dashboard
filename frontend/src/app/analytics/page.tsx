"use client";
/**
 * Analytics — what happened, what needs attention, and why.
 *
 * Read top to bottom, stopping as soon as the question is answered:
 *
 *   1. Weekly Summary  — the last 7 days: what needs a person, four figures
 *                        against last week, and one row per day.
 *   2. Climate         — three plain questions, each with a one-line answer
 *                        and one chart:
 *                          - How much of the time was it comfortable?
 *                          - When in the day does it get hot (or dry)?
 *                          - Does spraying cool the greenhouse?
 *   3. Technical       — closed by default: the statistics (exceedance, mean,
 *                        median, spread, skew) for the team when a question
 *                        above needs digging into.
 *
 * Every statistic is computed server-side (services/analytics_service.py and
 * services/weekly_summary.py); this page renders and explains.
 */
import { useState } from "react";
import useSWR from "swr";
import { clsx } from "clsx";
import {
  Thermometer, Droplets, BarChart3, Clock, CloudDrizzle, AlertCircle,
  Target, TrendingUp, Timer, PieChart, Wrench,
} from "lucide-react";

import PageHeader from "@/components/ui/PageHeader";
import { swrFetcher } from "@/lib/api";
import { useFarmSelection } from "@/hooks/useFarmSelection";
import Header from "@/components/layout/Header";
import CoverageNotice from "@/components/analytics/CoverageNotice";
import TimeInRangeBar from "@/components/analytics/TimeInRangeBar";
import { Panel, CardHeader, StatCard, MetricTile, CardFooterNote } from "@/components/analytics/ui";
import DistributionChart from "@/components/analytics/DistributionChart";
import DiurnalChart from "@/components/analytics/DiurnalChart";
import SprayEffectPanel from "@/components/analytics/SprayEffectPanel";
import WeeklySummary from "@/components/analytics/WeeklySummary";
import type { AnalyticsSummary, ParameterAnalytics, Diurnal, TimeInRange } from "@/types/analytics";
import { deriveConnectionStatus } from "@/lib/connection";

const RANGES = [
  { label: "24 hours", value: "-24h" },
  { label: "7 days",   value: "-7d"  },
  { label: "30 days",  value: "-30d" },
  { label: "90 days",  value: "-90d" },
];

const PARAMS = [
  { key: "temperature" as const, label: "Temperature", unit: "°C", icon: Thermometer, color: "var(--chart-temp)" },
  { key: "humidity"    as const, label: "Humidity",    unit: "%",  icon: Droplets,    color: "var(--chart-hum)"  },
];

const hh = (h: number) => `${String(h).padStart(2, "0")}:00`;

/** A section is a question; its heading says so in plain words. */
function Question({ icon: Icon, title, children }: {
  icon: typeof Clock; title: string; children: React.ReactNode;
}) {
  return (
    <section>
      <h2 className="flex items-center gap-2 text-base font-semibold text-slate-100 mb-3">
        <Icon size={16} className="text-slate-400" /> {title}
      </h2>
      {children}
    </section>
  );
}

/** One sentence that answers the card's question before the chart. */
function Answer({ children }: { children: React.ReactNode }) {
  return <p className="text-[15px] text-slate-200 mt-1 mb-4 leading-relaxed">{children}</p>;
}

function comfortSentence(tir: TimeInRange) {
  const optimal = Math.round(tir.optimal_fraction * 100);
  const top = [...tir.bands].sort((a, b) => b.fraction - a.fraction)[0];
  if (!top) return null;
  if (top.status === "optimal") return <>Mostly in the good range: <b>{optimal} %</b> of the time.</>;
  return (
    <>
      Mostly <b>{top.label.toLowerCase()}</b> ({Math.round(top.fraction * 100)} % of the time).
      In the good range only <b>{optimal} %</b> of the time.
    </>
  );
}

function daySentence(d: Diurnal, isHumidity: boolean, unit: string) {
  const hours = d.hours.filter((h) => h.mean != null) as { hour: number; mean: number }[];
  if (!hours.length) return null;
  const pick = isHumidity
    ? hours.reduce((a, b) => (b.mean < a.mean ? b : a))
    : hours.reduce((a, b) => (b.mean > a.mean ? b : a));
  return (
    <>
      {isHumidity ? "Driest" : "Hottest"} around <b>{hh(pick.hour)}</b>, about{" "}
      <b>{pick.mean.toFixed(isHumidity ? 0 : 1)} {unit}</b> on an average day.
    </>
  );
}

// ── Technical details (closed by default) ──────────────────────────────────

function ParameterHealth({ p, unit, label }: { p: ParameterAnalytics; unit: string; label: string }) {
  const ex = p.exceedance;
  const tir = p.time_in_range;
  if (!ex || !tir) return <p className="text-sm text-slate-600 py-4">No data for {label.toLowerCase()}.</p>;
  const optimalPct = tir.optimal_fraction * 100;
  const longestH = ex.longest_episode_minutes / 60;
  const totalH = ex.total_minutes_above / 60;
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
      <StatCard
        icon={Target} label="Time in target range"
        value={optimalPct.toFixed(0)} unit="%"
        tone={optimalPct >= 70 ? "good" : "warn"}
        badge={optimalPct >= 70 ? "Healthy" : optimalPct >= 30 ? "Below target" : "Well below target"}
        facts={`${tir.bands.find((b) => b.status === "optimal")?.count.toLocaleString() ?? "—"} of ${tir.n.toLocaleString()} readings in the target band.`}
        note="The target band is an operator-set goal, not a measured value."
      />
      <StatCard
        icon={TrendingUp} label={`Above ${ex.threshold}${unit}`}
        value={(ex.probability * 100).toFixed(0)} unit="%"
        tone={ex.probability > 0.3 ? "warn" : "good"}
        badge={ex.probability > 0.7 ? "Almost always" : ex.probability > 0.3 ? "Frequent" : "Occasional"}
        facts={`${ex.count_above.toLocaleString()} of ${ex.n.toLocaleString()} readings over the ${ex.threshold}${unit} alert threshold.`}
        note="Share of monitored readings, see the coverage note."
      />
      <StatCard
        icon={Timer} label="Longest stretch above"
        value={longestH >= 1 ? longestH.toFixed(1) : ex.longest_episode_minutes.toFixed(0)}
        unit={longestH >= 1 ? "hours" : "min"}
        tone={longestH >= 2 ? "warn" : "neutral"}
        badge={`${ex.episodes} stretch${ex.episodes === 1 ? "" : "es"}`}
        facts={`${totalH >= 1 ? `${totalH.toFixed(1)} hours` : `${ex.total_minutes_above.toFixed(0)} min`} above ${ex.threshold}${unit} in total.`}
        note="One long stretch is harder on the crop than the same hours in short spikes."
      />
    </div>
  );
}

function Distribution({ data }: { data: AnalyticsSummary }) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      {PARAMS.map(({ key, label, unit, color, icon: Icon }) => {
        const p = data.parameters[key];
        if (!p.histogram || !p.describe) {
          return (
            <Panel key={key} className="p-5">
              <CardHeader icon={Icon} title={label} />
              <p className="text-sm text-slate-500 mt-4">Not enough {label.toLowerCase()} data in this period.</p>
            </Panel>
          );
        }
        const d = p.describe;
        const skewed = Math.abs(d.skewness ?? 0) > 0.3;
        return (
          <Panel key={key} className="p-5">
            <CardHeader icon={Icon} title={`${label} spread`} subtitle={`${d.n.toLocaleString()} readings`}
              badge={skewed ? "Skewed" : "Symmetric"} badgeTone={skewed ? "warn" : "neutral"} />
            <dl className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 my-5">
              <MetricTile label="Mean" value={`${d.mean.toFixed(1)}${unit}`} emphasis={!skewed} emphasisLabel="typical" />
              <MetricTile label="Median" value={`${d.median.toFixed(1)}${unit}`} emphasis={skewed} emphasisLabel="use this" />
              <MetricTile label="Std dev" value={`± ${d.sd.toFixed(2)}`} />
              <MetricTile label="Range" value={`${d.min.toFixed(1)}–${d.max.toFixed(1)}`} />
            </dl>
            <DistributionChart histogram={p.histogram} describe={d} threshold={data.thresholds[key]} unit={unit} color={color} />
            {d.skewness != null && skewed && (
              <CardFooterNote>
                Skew {d.skewness.toFixed(2)}: the median{" "}
                <span className="font-mono-num text-slate-400">{d.median.toFixed(1)}{unit}</span> describes a
                typical reading better than the mean.
              </CardFooterNote>
            )}
          </Panel>
        );
      })}
    </div>
  );
}

// ── Page ───────────────────────────────────────────────────────────────────

export default function AnalyticsPage() {
  const { farm, setFarm, farms } = useFarmSelection();
  const [range, setRange] = useState("-7d");

  const { data, isLoading, error, mutate } = useSWR<AnalyticsSummary>(
    `/api/analytics/summary?farm=${farm}&range=${range}`,
    swrFetcher,
    { revalidateOnFocus: false },
  );

  const connectionStatus = deriveConnectionStatus(error, data);

  return (
    <div className="flex flex-col h-screen overflow-hidden">
      <Header
        selectedFarm={farm} farms={farms} onFarmChange={setFarm}
        connectionStatus={connectionStatus}
        lastUpdated={data ? new Date(data.generated_at) : null}
        isLoading={isLoading} onRefresh={() => mutate()}
      />

      <main className="flex-1 overflow-y-auto p-5">
        <div className="max-w-screen-2xl mx-auto space-y-8">

          <PageHeader
            icon={BarChart3} title="Analytics"
            description="What happened this week and whether anything needs you, then how the greenhouse climate behaved."
          />

          {/* 1. The answer first */}
          <WeeklySummary farm={farm} />

          {/* 2. Climate, as plain questions */}
          <div className="pt-6 border-t border-surface-border space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-slate-100">Climate</h2>
                <p className="text-sm text-slate-500 mt-0.5">How the greenhouse behaved over the period you pick.</p>
              </div>
              <div className="flex items-center gap-1 bg-surface-card border border-surface-border rounded-lg p-0.5">
                {RANGES.map((r) => (
                  <button
                    key={r.value}
                    onClick={() => setRange(r.value)}
                    className={clsx(
                      "px-3 py-1.5 rounded-md text-xs font-medium transition-colors",
                      range === r.value
                        ? "bg-brand-green/15 text-brand-green"
                        : "text-slate-400 hover:text-slate-200",
                    )}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            </div>

            {isLoading && !data && (
              <div className="space-y-4">
                {[0, 1, 2].map((i) => <div key={i} className="h-40 rounded-xl bg-surface-hover animate-pulse" />)}
              </div>
            )}

            {error && (
              <Panel className="flex items-center gap-3 p-5 border-red-500/30 bg-red-500/10">
                <AlertCircle size={18} className="text-red-400 shrink-0" />
                <p className="text-sm text-red-300">Could not load the climate figures for this period.</p>
              </Panel>
            )}

            {data && (
              <>
                {/* Kampot reports only in daytime; every share below is of the
                    hours that were observed, and this says which those were. */}
                <CoverageNotice coverage={data.parameters.temperature.coverage} />

                <Question icon={PieChart} title="How much of the time was it comfortable?">
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                    {PARAMS.map(({ key, label, unit, icon: Icon }) => {
                      const tir = data.parameters[key].time_in_range;
                      return (
                        <Panel key={key} className="p-5">
                          <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                            <Icon size={13} /> {label}
                          </p>
                          {tir ? (
                            <>
                              <Answer>{comfortSentence(tir)}</Answer>
                              <TimeInRangeBar bands={tir.bands} unit={unit} />
                            </>
                          ) : <Answer>No {label.toLowerCase()} readings in this period.</Answer>}
                        </Panel>
                      );
                    })}
                  </div>
                </Question>

                <Question icon={Clock} title="When in the day does it get hot or dry?">
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                    {PARAMS.map(({ key, label, unit, color, icon: Icon }) => {
                      const d = data.parameters[key].diurnal;
                      return (
                        <Panel key={key} className="p-5">
                          <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                            <Icon size={13} /> {label} through the day
                          </p>
                          {d ? (
                            <>
                              <Answer>{daySentence(d, key === "humidity", unit)}</Answer>
                              <DiurnalChart diurnal={d} threshold={data.thresholds[key]} unit={unit} color={color} />
                            </>
                          ) : <Answer>No hourly data in this period.</Answer>}
                        </Panel>
                      );
                    })}
                  </div>
                </Question>

                <Question icon={CloudDrizzle} title="Does spraying cool the greenhouse?">
                  <Panel className="p-5">
                    <SprayEffectPanel effect={data.spray.effect} water={data.spray.water_efficiency} />
                  </Panel>
                </Question>

                {/* 3. For the team, when a question above needs digging into */}
                <details className="group rounded-xl border border-surface-border bg-surface-card">
                  <summary className="flex items-center gap-2 cursor-pointer select-none px-5 py-3.5 text-sm font-medium text-slate-300 hover:text-slate-100">
                    <Wrench size={14} className="text-slate-400" />
                    Statistics for the technical team
                    <span className="text-xs font-normal text-slate-500">
                      (threshold exceedance, mean, median, spread)
                    </span>
                  </summary>
                  <div className="px-5 pb-5 space-y-6">
                    {PARAMS.map(({ key, label, unit }) => (
                      <div key={key}>
                        <p className="text-[11px] font-semibold text-slate-400 uppercase tracking-widest mb-2">{label}</p>
                        <ParameterHealth p={data.parameters[key]} unit={unit} label={label} />
                      </div>
                    ))}
                    <Distribution data={data} />
                    <p className="text-xs text-slate-500">
                      Generated {new Date(data.generated_at).toLocaleString()} · farm {data.farm} ·
                      period {data.range_days} days · methodology in ANALYTICS_METHODOLOGY.md
                    </p>
                  </div>
                </details>
              </>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
