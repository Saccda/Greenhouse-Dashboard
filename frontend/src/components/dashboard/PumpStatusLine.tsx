"use client";
/**
 * PumpStatusLine — "when did this farm last spray, and is that a problem?"
 *
 * The dashboard could say "did not run in the last 24 h" but never "last ran
 * 34 days ago", so a pump that had silently stopped for a month looked the
 * same as one that had a quiet day. This line answers from the permanent spray
 * log (GET /api/sensors/last-spray), which outlives InfluxDB's 30 days.
 *
 * It stays quiet when things are fine: one plain line of text. It only takes a
 * coloured background when the gap is a problem, and the problem is judged by
 * heat, not by days: a week without spraying in the cool season is normal; a
 * week of 37 °C afternoons is not.
 */
import Link from "next/link";
import useSWR from "swr";
import { ArrowUpRight, Droplet, Lock, AlertTriangle } from "lucide-react";
import { format, formatDistanceToNowStrict, parseISO } from "date-fns";
import { clsx } from "clsx";

import { swrFetcher } from "@/lib/api";
import type { LastSprayResponse } from "@/types";

function ago(iso: string) {
  return formatDistanceToNowStrict(parseISO(iso), { addSuffix: true });
}

function daysSince(iso: string) {
  return Math.floor((Date.now() - parseISO(iso).getTime()) / 86_400_000);
}

export default function PumpStatusLine({ farm }: { farm: string }) {
  const { data } = useSWR<LastSprayResponse>(
    `/api/sensors/last-spray?farm=${farm}`, swrFetcher, { refreshInterval: 60_000 },
  );

  if (!data || (!data.last_spray && !data.record_since && !data.spraying_now)) return null;

  const last = data.last_spray;
  const tone = data.status === "locked" || data.status === "alarm" ? "danger"
    : data.status === "watch" ? "warn" : "plain";

  // ── The headline: when it last sprayed ──────────────────────────────────
  let headline: React.ReactNode;
  if (data.spraying_now && data.ongoing_start) {
    headline = <>Spraying now · started {format(parseISO(data.ongoing_start), "HH:mm")}</>;
  } else if (last) {
    headline = (
      <>
        Last spray <strong className="font-semibold">{ago(last.end_time)}</strong>
        <span className="text-slate-400">
          {" · "}{format(parseISO(last.start_time), "d MMM, HH:mm")}
          {" · ran "}{last.duration_minutes < 1
            ? `${Math.round(last.duration_minutes * 60)} s`
            : `${last.duration_minutes.toFixed(1)} min`}
          {last.incomplete && " (cut short by a data gap)"}
        </span>
      </>
    );
  } else if (data.record_since) {
    const d = daysSince(data.record_since);
    headline = (
      <>
        <strong className="font-semibold">No spray in {d} days</strong>
        <span className="text-slate-400">
          {" · "}none since records begin, {format(parseISO(data.record_since), "d MMM")}
        </span>
      </>
    );
  }

  // ── Why it matters, only when it does ───────────────────────────────────
  let detail: React.ReactNode = null;
  if (data.status === "locked" && data.locked_since) {
    detail = (
      <>
        The pump has been <strong>locked out for {daysSince(data.locked_since)} days</strong>{" "}
        (since {format(parseISO(data.locked_since), "d MMM")}) after the tank ran empty.
        Nothing will spray until it is released — see below.
      </>
    );
  } else if ((data.status === "alarm" || data.status === "watch") && data.watch_above_c != null) {
    const n = data.hot_days_since ?? 0;
    detail = (
      <>
        Since then it went above <strong>{data.watch_above_c.toFixed(1)} °C</strong> on{" "}
        <strong>{n} day{n === 1 ? "" : "s"}</strong>
        {data.hottest_since != null && <> (hottest {data.hottest_since.toFixed(1)} °C)</>}
        {" "}without the pump running. {data.status === "alarm"
          ? "It should have sprayed. Check the setpoint, relay and power."
          : "Worth a look if it happens again."}
        {data.watch_source === "config" && (
          <span className="text-slate-400">
            {" "}({data.watch_above_c.toFixed(1)} °C is a default line; set the spray band once from
            Control so this uses the real one.)
          </span>
        )}
      </>
    );
  }

  const Icon = data.status === "locked" ? Lock : tone === "plain" ? Droplet : AlertTriangle;

  return (
    <section
      className={clsx(
        "flex items-start gap-3 rounded-xl text-[13px] leading-relaxed",
        tone === "plain" && "px-1 text-slate-300",
        tone === "warn" && "px-4 py-3 bg-amber-500/10 border border-amber-500/30 text-slate-200",
        tone === "danger" && "px-4 py-3 bg-red-500/10 border border-red-500/40 text-slate-200",
      )}
    >
      <Icon
        size={16}
        className={clsx(
          "shrink-0 mt-0.5",
          tone === "plain" && "text-[color:var(--info-ink)]",
          tone === "warn" && "text-[color:var(--warn-ink)]",
          tone === "danger" && "text-[color:var(--danger-ink)]",
        )}
      />
      <div className="min-w-0 flex-1">
        <p className={clsx(tone === "danger" && "text-[color:var(--danger-ink)]")}>{headline}</p>
        {detail && <p className="mt-1 max-w-3xl">{detail}</p>}
      </div>
      {tone !== "plain" && data.status !== "locked" && (
        <Link
          href="/control"
          className="shrink-0 flex items-center gap-1 text-[11px] font-medium text-slate-300 hover:text-slate-100 transition-colors mt-0.5"
        >
          Control <ArrowUpRight size={12} />
        </Link>
      )}
    </section>
  );
}
