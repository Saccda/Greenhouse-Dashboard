"use client";
/**
 * SpraySwitch — spraying ON / OFF / AUTO in one click, for Kampot and Kep.
 * A HAND-OFF-AUTO selector for the spray pump, without typing P5/P6:
 *
 *   On    sprays now, whatever the temperature, until Off or Auto is pressed.
 *   Off   never sprays, however hot.
 *   Auto  sprays by the R3 setpoint (the farm's normal band), as designed.
 *
 * It and Setpoint Programming share one truth, R3's band (see
 * services/spray_switch.py), and SetpointPanel locks R3 while On or Off, so
 * the two can never undo each other.
 */
import { useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { clsx } from "clsx";
import { format, parseISO } from "date-fns";
import { CloudDrizzle, Power, PowerOff, Thermometer, type LucideIcon } from "lucide-react";

import { swrFetcher, API_BASE } from "@/lib/api";
import { useAuth } from "@/hooks/useAuth";

export type SprayMode = "on" | "off" | "auto";

export interface SwitchState {
  farm:   string;
  mode:   SprayMode;
  locked: boolean;
  band:   { low: number; high: number } | null;
  normal: { low: number; high: number } | null;
  /** Whether the dry-run guard watches this pump (Kampot only today). */
  protected: boolean;
  /** Minutes the pump may run with no sign of water before protection stops it. */
  guard_minutes: number;
  /** Where the spray band lives: "R3" (Kampot, Kep) or "CH2" (campus). */
  channel: "R3" | "CH2";
  by:     string | null;
  at:     string | null;
}

const BUTTONS: { mode: SprayMode; label: string; Icon: LucideIcon; pressed: string; hover: string; lamp: string }[] = [
  {
    mode: "on", label: "On", Icon: Power,
    pressed: "border-brand-green/50 bg-brand-green/15 text-brand-green",
    hover: "enabled:hover:border-brand-green/50 enabled:hover:text-brand-green",
    lamp: "bg-brand-green shadow-[0_0_6px_rgba(74,222,128,0.9)]",
  },
  {
    mode: "off", label: "Off", Icon: PowerOff,
    pressed: "border-red-500/40 bg-red-500/10 text-[color:var(--danger-ink)]",
    hover: "enabled:hover:border-red-500/40 enabled:hover:text-[color:var(--danger-ink)]",
    lamp: "bg-red-500 shadow-[0_0_6px_rgba(239,68,68,0.8)]",
  },
  {
    mode: "auto", label: "Auto", Icon: Thermometer,
    pressed: "border-cyan-500/50 bg-cyan-500/10 text-cyan-800",
    hover: "enabled:hover:border-cyan-500/50 enabled:hover:text-cyan-800",
    lamp: "bg-cyan-500 shadow-[0_0_6px_rgba(6,182,212,0.9)]",
  },
];

export default function SpraySwitch({ farm, canWrite }: { farm: string; canWrite: boolean }) {
  const { logout } = useAuth();
  const { mutate: mutateGlobal } = useSWRConfig();
  const key = `/api/spray-switch?farm=${farm}`;
  const { data, mutate } = useSWR<SwitchState>(key, swrFetcher, { refreshInterval: 15_000 });
  const [sending, setSending] = useState<SprayMode | null>(null);
  const [error, setError] = useState<string | null>(null);

  const send = async (mode: SprayMode) => {
    if (!data || data.mode === mode || sending) return;
    setSending(mode);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/spray-switch`, {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ farm, mode }),
      });
      if (res.status === 401) { logout(); return; }
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        throw new Error(body?.detail ?? `Failed (${res.status})`);
      }
      await mutate(await res.json(), { revalidate: false });
      // Whichever setpoint panel is on screen re-reads what was just sent.
      mutateGlobal(farm === "campus" ? "/api/campus/setpoint" : `/api/setpoint?farm=${farm}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not reach the controller");
    } finally {
      setSending(null);
    }
  };

  const disabled = !canWrite || !data || data.locked || !data.normal || !!sending;
  const who = data?.by
    ? ` · by ${data.by}${data.at ? `, ${format(parseISO(data.at), "d MMM HH:mm")}` : ""}`
    : "";

  const status = !data ? "…"
    : data.locked ? "Locked out: the tank ran dry. Release the lockout above first."
      : !data.normal ? `Send ${data.channel}'s normal setpoint once below, then these buttons work.`
        : data.mode === "on"
          ? `Spraying now, whatever the temperature, until you press Off or Auto${who}.`
          : data.mode === "off"
            ? `Will not spray, however hot${who}.`
            : `Sprays by the setpoint: when above ${data.normal.high} °C.`;

  return (
    <div className="rounded-xl border border-surface-border bg-surface-hover/50 p-3">
      <p className="flex items-center gap-1.5 mb-2.5 text-[11px] font-semibold uppercase tracking-widest text-slate-400">
        <CloudDrizzle size={13} className="text-cyan-800" /> Spraying
      </p>

      {/* Three push buttons, like a panel's HAND / OFF / AUTO: the one in
          force sits pressed in and lit, the others stand raised and ready. */}
      <div role="group" aria-label="Spraying" className="grid grid-cols-3 gap-2">
        {BUTTONS.map(({ mode: m, label, Icon, pressed, hover, lamp }) => {
          const active = data?.mode === m;
          const busy = sending === m;
          return (
            <button
              key={m}
              type="button"
              aria-pressed={active}
              disabled={disabled || active}
              onClick={() => send(m)}
              className={clsx(
                "relative flex h-16 flex-col items-center justify-center gap-1 rounded-xl border",
                "text-xs font-bold uppercase tracking-wider transition-all duration-150 select-none",
                active
                  // Pressed in: tinted, inset, lit.
                  ? clsx(pressed, "shadow-[inset_0_2px_5px_rgba(0,0,0,0.18)]")
                  // Raised and ready: a lip underneath, lifts on hover, sinks on press.
                  : clsx(
                    "border-surface-border border-b-[3px] bg-surface-card text-slate-300 shadow-sm",
                    "enabled:hover:-translate-y-px enabled:hover:shadow-md",
                    "enabled:active:translate-y-px enabled:active:border-b",
                    hover, "disabled:opacity-50",
                  ),
                "disabled:cursor-not-allowed",
                active && "disabled:cursor-default",
              )}
            >
              <Icon size={19} strokeWidth={2.5} className={clsx(busy && "animate-pulse")} />
              {busy ? "…" : label}
              {active && <span className={clsx("absolute right-2 top-2 h-1.5 w-1.5 rounded-full", lamp)} />}
            </button>
          );
        })}
      </div>

      <p className={clsx(
        "mt-2 text-[11px] leading-snug",
        data?.locked || (data && data.mode !== "auto") ? "text-[color:var(--warn-ink)]" : "text-slate-500",
      )}>
        {status}
      </p>
      {data?.mode === "on" && !data.locked && (data.protected ? (
        <p className="mt-1 text-[11px] leading-snug text-slate-500">
          Pump protection still watches it: if after {data.guard_minutes} min the greenhouse has not
          cooled and its humidity has not risen, it is treated as an empty tank and stopped.
        </p>
      ) : (
        // Kep and campus have no dry-run guard: say so, plainly.
        <p className="mt-1 text-[11px] leading-snug text-[color:var(--warn-ink)]">
          This farm has no pump protection: nothing stops the pump if the tank runs dry.
          Press Off or Auto when you are done.
        </p>
      ))}
      {error && <p className="mt-1 text-[11px] text-[color:var(--danger-ink)]">{error}</p>}
    </div>
  );
}
