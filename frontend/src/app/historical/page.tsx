"use client";
import { useState, useEffect, useMemo, Fragment } from "react";
import useSWR from "swr";
import useSWRInfinite from "swr/infinite";
import { format, subDays, parseISO } from "date-fns";
import { clsx } from "clsx";
import {
  CalendarDays, CloudDrizzle, History,
} from "lucide-react";

import WaterMeterCard from "@/components/historical/WaterMeterCard";
import PageHeader from "@/components/ui/PageHeader";
import { swrFetcher } from "@/lib/api";
import Header from "@/components/layout/Header";
import SensorChart from "@/components/charts/SensorChart";
import SprayEventsTable from "@/components/dashboard/SprayEventsTable";
import { DateRangePicker, AggregationDropdown, type RangePreset } from "@/components/historical/DateRangeControls";
import { useFarmSelection } from "@/hooks/useFarmSelection";
import { fmt } from "@/lib/stats";
import type { HistoryResponse, SprayStatsResponse, Aggregation, LatestResponse } from "@/types";
import { deriveConnectionStatus } from "@/lib/connection";

const today    = () => format(new Date(), "yyyy-MM-dd");
const nDaysAgo = (n: number) => format(subDays(new Date(), n), "yyyy-MM-dd");

function autoAgg(start: string, end: string): Aggregation {
  const days = (new Date(end).getTime() - new Date(start).getTime()) / 86_400_000;
  if (days <= 1)  return "5m";
  if (days <= 7)  return "1h";
  if (days <= 30) return "6h";
  return "1d";
}

// Options offered alongside "Auto" - kept in the same safe tier as autoAgg's own thresholds,
// since the backend applies no validation or row cap of its own on this parameter.
function aggOptionsFor(start: string, end: string): Aggregation[] {
  const days = (new Date(end).getTime() - new Date(start).getTime()) / 86_400_000;
  if (days <= 1)  return ["5m", "15m", "1h"];
  if (days <= 7)  return ["15m", "1h", "6h"];
  if (days <= 30) return ["1h", "6h", "1d"];
  return ["6h", "1d"];
}

const QUICK: RangePreset[] = [
  { label: "Today",     start: () => today(),     end: () => today()     },
  { label: "Yesterday", start: () => nDaysAgo(1),  end: () => nDaysAgo(1) },
  { label: "Last 7d",   start: () => nDaysAgo(6),  end: () => today()     },
  { label: "Last 30d",  start: () => nDaysAgo(29), end: () => today()     },
];

const CHANNEL_KEY = /^(relay\d+|CH\d+)$/;

interface RelayColumn { key: string; label: string; isPump: boolean }

/** One raw reading's relay state: a green ON pill, or a quiet Off. */
function RelayCell({ value, isPump }: { value: number | null | undefined; isPump: boolean }) {
  if (value == null) return <span className="text-slate-600">—</span>;
  if (value < 0.5) return <span className="text-slate-500 text-xs">Off</span>;
  return (
    <span className={clsx(
      "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold",
      isPump ? "bg-cyan-500/20 text-cyan-800 ring-1 ring-cyan-500/40"
             : "bg-brand-green/20 text-brand-green ring-1 ring-brand-green/40",
    )}>
      ON
    </span>
  );
}

/** Every column heading the same shape: a name, and a quiet unit or relay number under it. */
function HeadCell({ title, sub, align = "center", pump }: {
  title: string; sub: string; align?: "left" | "center"; pump?: boolean;
}) {
  return (
    <th className={clsx(
      "bg-surface-card border-b border-surface-border pt-2 pb-2.5 px-2 first:pl-0 font-semibold",
      align === "left" ? "text-left" : "text-center",
    )}>
      <span className={clsx(
        "inline-flex items-center gap-1 text-xs uppercase tracking-wider",
        pump ? "text-cyan-800" : "text-slate-300",
      )}>
        {pump && <CloudDrizzle size={12} />}
        {title}
      </span>
      <span className="block mt-0.5 text-[11px] font-normal text-slate-500">{sub}</span>
    </th>
  );
}

interface ReadingsPage {
  fields:      string[];
  rows:        ({ time: string } & Record<string, number | null | string>)[];
  has_more:    boolean;
  next_before: string | null;
}

/** A pause in reporting longer than this gets its own "no readings" row. */
const GAP_MS = 5 * 60_000;

function gapText(ms: number) {
  const min = Math.round(ms / 60_000);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60), m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function SprayStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="bg-surface-hover rounded-lg px-4 py-3 text-center border border-surface-border">
      <p className="text-[11px] text-slate-500 uppercase tracking-wider mb-1">{label}</p>
      <p className="text-lg font-bold font-mono-num text-cyan-800">{value}</p>
    </div>
  );
}

export default function HistoricalPage() {
  const { farm, setFarm, farms } = useFarmSelection();
  // "measured" means a flow meter is installed and the WaterMeterCard below
  // carries the figure; the runtime estimate is then redundant.
  const waterSource = farms.find((f) => f.id === farm)?.water_source ?? "none";
  const [start, setStart] = useState(nDaysAgo(6));
  const [end,   setEnd]   = useState(today());
  const [aggMode, setAggMode] = useState<"auto" | Aggregation>("auto");

  const computedAgg = useMemo(() => autoAgg(start, end), [start, end]);
  const aggOptions  = useMemo(() => aggOptionsFor(start, end), [start, end]);

  // If the range changes and the manually-picked aggregation is no longer in the safe
  // tier for it, fall back to auto rather than silently sending an unsafe value.
  useEffect(() => {
    if (aggMode !== "auto" && !aggOptions.includes(aggMode)) setAggMode("auto");
  }, [aggMode, aggOptions]);

  const agg = aggMode === "auto" ? computedAgg : aggMode;

  const { data: history, isLoading, error, mutate } = useSWR<HistoryResponse>(
    `/api/sensors/history?farm=${farm}&start_date=${start}&end_date=${end}&agg=${agg}`,
    swrFetcher,
    { revalidateOnFocus: false },
  );

  const { data: sprayStats, isLoading: sprayLoading } = useSWR<SprayStatsResponse>(
    `/api/sensors/spray-stats?farm=${farm}&start_date=${start}&end_date=${end}`,
    swrFetcher,
    { revalidateOnFocus: false },
  );

  const connectionStatus = deriveConnectionStatus(error, history);
  const stats = sprayStats?.stats;

  // The table is the raw record, not the chart's averages: every reading as
  // the farm sent it, newest first, 500 at a time (a month at Kampot is ~86k).
  const readingsUrl = `/api/sensors/readings?farm=${farm}&start_date=${start}&end_date=${end}&limit=500`;
  const {
    data: pages, size: pageCount, setSize: setPageCount,
    isLoading: readingsLoading, isValidating: readingsValidating, mutate: mutateReadings,
  } = useSWRInfinite<ReadingsPage>(
    (i, prev: ReadingsPage | null) =>
      i === 0 ? readingsUrl
        : prev?.has_more && prev.next_before
          ? `${readingsUrl}&before=${encodeURIComponent(prev.next_before)}` : null,
    swrFetcher,
    { revalidateOnFocus: false, revalidateFirstPage: false },
  );
  const readings = useMemo(() => (pages ?? []).flatMap((p) => p.rows), [pages]);
  const hasOlder = !!pages?.[pages.length - 1]?.has_more;
  const loadingOlder = readingsValidating && pageCount > (pages?.length ?? 0);

  // Only for the relay names ("Spray Pump", "Cooling System"). Same key as the
  // Control page, so the two share one cached response.
  const { data: latest } = useSWR<LatestResponse>(
    `/api/sensors/latest?farm=${farm}`, swrFetcher, { revalidateOnFocus: false },
  );
  const sprayField = farms.find((f) => f.id === farm)?.spray_field ?? "relay3";

  /* Relay columns, in the farm's own order. A channel that is unassigned
     ("Channel 5") and stayed off for the whole range has nothing to say, so
     it is dropped and named in a note instead. Named relays always show,
     even when idle: an idle spray pump is the finding. */
  const fieldsInTable = pages?.[0]?.fields;
  const { relayCols, hiddenIdle } = useMemo(() => {
    // Columns come from the raw feed; "ever ON in the range" from the chart's
    // series, which covers the whole range rather than the pages loaded so far.
    const series = history?.series ?? {};
    const present = (fieldsInTable ?? Object.keys(series)).filter((k) => CHANNEL_KEY.test(k));
    const keys = latest?.relays?.length
      ? latest.relays.map((r) => r.key).filter((k) => present.includes(k))
      : [...present].sort();
    const labelOf = (k: string) => latest?.relays?.find((r) => r.key === k)?.label ?? k;
    const cols: RelayColumn[] = [];
    const hidden: string[] = [];
    for (const key of keys) {
      const label = labelOf(key);
      const everOn = (series[key] ?? []).some((p) => p.value > 0);
      if (history && !everOn && /^Channel \d+$/.test(label)) hidden.push(key);
      else cols.push({ key, label, isPump: key === sprayField });
    }
    return { relayCols: cols, hiddenIdle: hidden };
  }, [history, fieldsInTable, latest, sprayField]);


  return (
    <div className="flex flex-col h-screen overflow-hidden">
      <Header
        selectedFarm={farm} farms={farms} onFarmChange={setFarm}
        connectionStatus={connectionStatus} lastUpdated={history ? new Date() : null}
        isLoading={isLoading} onRefresh={() => { mutate(); mutateReadings(); }}
      />

      <main className="flex-1 overflow-y-auto p-5">
        <div className="max-w-screen-2xl mx-auto space-y-5">

          <PageHeader icon={History} title="Historical" description="Sensor readings over a date range you choose. Longer ranges are averaged into wider buckets so the chart stays readable — the aggregation in use is shown with the controls below." />

        {/* Date range controls */}
        <section className="bg-surface-card border border-surface-border rounded-xl p-4">
          <div className="flex flex-wrap items-center gap-3">
            <span className="flex items-center gap-2 text-xs font-semibold text-slate-400 uppercase tracking-wider">
              <CalendarDays size={13} /> Date Range
            </span>
            <DateRangePicker
              start={start} end={end} presets={QUICK}
              onChange={(s, e) => { setStart(s); setEnd(e); }}
            />
            <div className="hidden sm:block w-px h-6 bg-surface-border" />
            <span className="text-xs font-semibold text-slate-400 uppercase tracking-wider">Aggregation</span>
            <AggregationDropdown
              value={aggMode} autoValue={computedAgg} options={aggOptions}
              onChange={setAggMode}
            />
          </div>
        </section>

        {/* Sensor trend chart */}
        <section className="bg-surface-card border border-surface-border rounded-xl p-4">
          <h2 className="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-4">
            Sensor Trend — {start} to {end}
          </h2>
          <SensorChart
            temperature={history?.series?.temperature}
            humidity={history?.series?.humidity}
            relay3={history?.series?.relay3}
            isLoading={isLoading && !history}
          />
        </section>

        {/* Spray events */}
        <section className="bg-surface-card border border-surface-border rounded-xl p-4">
          <h2 className="flex items-center gap-2 text-xs font-semibold text-slate-400 uppercase tracking-wider mb-4">
            <CloudDrizzle size={13} className="text-cyan-400" />
            Spray Events — {start} to {end}
          </h2>

          {/* Summary KPIs */}
          {!sprayLoading && stats && stats.data_status !== "no_data" && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
              <SprayStat label="Total Sprays"    value={String(stats.total_sprays)} />
              <SprayStat label="Total Duration"  value={
                stats.total_spray_minutes < 60
                  ? `${fmt(stats.total_spray_minutes, 1)}m`
                  : `${fmt(stats.total_spray_minutes / 60, 1)}h`
              } />
              <SprayStat label="Avg Duration"    value={`${fmt(stats.avg_spray_minutes, 1)}m`} />
              {/* The estimate is a stand-in for a meter, so it is only shown
                  where there is no meter. On a farm that has one, the measured
                  card below carries the number, and repeating a guess beside a
                  measurement would only invite the reader to wonder which to
                  believe. "Not configured" was actively misleading there — it
                  reads as an oversight when the truth is that it is measured. */}
              {waterSource !== "measured" && (
                <SprayStat label="Est. Water Use" value={
                  stats.estimated_water_liters != null
                    ? `${fmt(stats.estimated_water_liters, 0)} L`
                    : "Not configured"
                } />
              )}
            </div>
          )}

          <SprayEventsTable
            stats={stats}
            isLoading={sprayLoading && !sprayStats}
            showDate={true}
            emptyText="No spray events in this date range"
          />
        </section>

        {/* Measured water, where a meter exists. Placed directly under the
            spray card so the meter's figure sits beside the estimate derived
            from runtime — the two disagreeing is the useful signal. */}
        <WaterMeterCard farm={farm} />

        {/* Readings table */}
        <section className="bg-surface-card border border-surface-border rounded-xl p-4">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 mb-4">
            <h2 className="text-xs font-semibold text-slate-400 uppercase tracking-wider">
              Readings &amp; Relays — {start} to {end}
            </h2>
            {readings.length > 0 && (
              <p className="text-xs text-slate-500">
                Every reading exactly as the farm sent it, newest first · showing{" "}
                {readings.length.toLocaleString()}
                {hasOlder ? ", back to " + format(parseISO(readings[readings.length - 1].time), "d MMM HH:mm") : " (all)"}.
              </p>
            )}
          </div>
          {readingsLoading && !pages ? (
            <div className="space-y-2">
              {Array.from({ length: 5 }).map((_, i) => (
                <div key={i} className="h-11 bg-surface-hover animate-pulse rounded" />
              ))}
            </div>
          ) : readings.length === 0 ? (
            <p className="text-sm text-slate-400 text-center py-6">No data for this range</p>
          ) : (
            // Bounded height rather than growing to 100 rows, so the header can
            // stick to the top of its own scroll area instead of scrolling away
            // and leaving three unlabelled columns of numbers.
            <>
            <div className="overflow-auto max-h-[36rem] -mx-1 px-1">
              {/* One table, one rhythm: fixed layout so every data column gets
                  the same width, everything but the time centred under its
                  heading, one font throughout with tabular figures so digits
                  still line up down a column. No divider between readings and
                  relays: they are one row of the same moment. */}
              <table className="w-full min-w-[36rem] table-fixed text-sm border-separate border-spacing-0 tabular-nums">
                <colgroup>
                  <col className="w-28" />
                  <col /><col />
                  {relayCols.map((c) => <col key={c.key} />)}
                </colgroup>
                <thead className="sticky top-0 z-10">
                  <tr className="align-bottom">
                    <HeadCell title="Time" sub="hh:mm:ss" align="left" />
                    <HeadCell title="Temperature" sub="°C" />
                    <HeadCell title="Humidity" sub="%" />
                    {relayCols.map((c) => (
                      <HeadCell
                        key={c.key}
                        title={c.label}
                        sub={c.key.replace(/^relay(\d+)$/, "Relay $1").replace(/^CH(\d+)$/, "Channel $1")}
                        pump={c.isPump}
                      />
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {readings.map((r, idx) => {
                    const t = parseISO(r.time);
                    const newer = readings[idx - 1];
                    const older = readings[idx + 1];
                    const newDay = !newer || format(parseISO(newer.time), "yyyy-MM-dd") !== format(t, "yyyy-MM-dd");
                    const gap = older ? t.getTime() - parseISO(older.time).getTime() : 0;
                    const num = (k: string) => (typeof r[k] === "number" ? (r[k] as number) : null);
                    const cols = 3 + relayCols.length;
                    return (
                      <Fragment key={r.time}>
                        {/* The date once per day, instead of on all ~2,900 rows. */}
                        {newDay && (
                          <tr>
                            <td colSpan={cols} className="pt-3 pb-1.5 text-xs font-semibold text-slate-400 border-b border-surface-border">
                              {format(t, "EEEE d MMMM yyyy")}
                            </td>
                          </tr>
                        )}
                        <tr className="hover:bg-surface-hover transition-colors">
                          <td className="py-2 text-slate-400 border-b border-surface-border/40">
                            {format(t, "HH:mm:ss")}
                          </td>
                          <td className="py-2 text-center text-slate-100 border-b border-surface-border/40">
                            {num("temperature")?.toFixed(1) ?? "—"}
                          </td>
                          <td className="py-2 text-center text-slate-100 border-b border-surface-border/40">
                            {num("humidity")?.toFixed(1) ?? "—"}
                          </td>
                          {relayCols.map((c) => (
                            <td key={c.key} className="py-2 text-center border-b border-surface-border/40">
                              <RelayCell value={num(c.key)} isPump={c.isPump} />
                            </td>
                          ))}
                        </tr>
                        {/* A pause in reporting would otherwise be invisible:
                            two rows hours apart look like any other two rows. */}
                        {gap > GAP_MS && (
                          <tr>
                            <td
                              colSpan={cols}
                              className="py-1.5 text-center text-xs text-[color:var(--warn-ink)] bg-amber-500/5 border-b border-surface-border/40"
                            >
                              No readings for {gapText(gap)}
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
              {hasOlder && (
                <div className="py-3 text-center">
                  <button
                    type="button"
                    onClick={() => setPageCount(pageCount + 1)}
                    disabled={loadingOlder}
                    className="rounded-lg px-4 py-1.5 text-sm text-slate-300 ring-1 ring-surface-border hover:bg-surface-hover disabled:opacity-60"
                  >
                    {loadingOlder ? "Loading…" : "Load older readings"}
                  </button>
                </div>
              )}
            </div>
            {hiddenIdle.length > 0 && (
              <p className="text-xs text-slate-500 mt-3">
                Not shown: {hiddenIdle.join(", ")}. They are unassigned and stayed off for the whole range.
              </p>
            )}
            </>
          )}
        </section>
        </div>
      </main>
    </div>
  );
}
