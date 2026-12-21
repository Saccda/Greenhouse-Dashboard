"use client";
/**
 * MultiSelect — a dropdown of checkboxes, styled like the page's <select>s.
 *
 * Nothing selected means "all", the same as the old "All types" option, so the
 * empty state needs no special value. The button names what is chosen ("Alert,
 * Resolved") while it fits, and counts it ("3 types") once it does not.
 *
 * Options may carry a group, shown as a small heading, so a long list (alert
 * types) can say which entries are critical without a second control.
 */
import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { clsx } from "clsx";

export interface MultiSelectOption {
  value: string;
  label: string;
  group?: string;
}

export default function MultiSelect({
  options, selected, onChange, allLabel, noun,
}: {
  options: MultiSelectOption[];
  selected: string[];
  onChange: (next: string[]) => void;
  /** Button text when nothing is selected, e.g. "All types". */
  allLabel: string;
  /** Plural noun for the count, e.g. "types" → "3 types". */
  noun: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // Close on a click outside or Escape, like a native select.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const toggle = (value: string) =>
    onChange(selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value]);

  const chosen = options.filter((o) => selected.includes(o.value));
  const buttonText =
    chosen.length === 0 ? allLabel
      : chosen.length <= 2 ? chosen.map((o) => o.label).join(", ")
        : `${chosen.length} ${noun}`;

  let lastGroup: string | undefined;

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={clsx(
          "flex items-center gap-1.5 bg-surface-card border text-xs rounded-lg px-3 py-1.5",
          "focus:outline-none focus:ring-1 focus:ring-brand-green/40 transition-colors",
          chosen.length
            ? "border-brand-green/40 text-slate-100"
            : "border-surface-border text-slate-300",
        )}
      >
        <span className="max-w-[16rem] truncate">{buttonText}</span>
        <ChevronDown size={13} className={clsx("text-slate-500 transition-transform", open && "rotate-180")} />
      </button>

      {open && (
        <div
          role="listbox"
          aria-multiselectable="true"
          className="absolute left-0 top-full mt-1 z-20 min-w-[12rem] max-w-[calc(100vw-2rem)]
                     bg-surface-card border border-surface-border rounded-lg shadow-lg py-1"
        >
          {options.map((o) => {
            const heading = o.group && o.group !== lastGroup ? o.group : null;
            lastGroup = o.group;
            const on = selected.includes(o.value);
            return (
              <div key={o.value}>
                {heading && (
                  <p className="px-3 pt-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    {heading}
                  </p>
                )}
                <button
                  type="button"
                  role="option"
                  aria-selected={on}
                  onClick={() => toggle(o.value)}
                  className="w-full flex items-center gap-2 px-3 py-1.5 text-xs text-left text-slate-300 hover:bg-surface-hover"
                >
                  <span
                    className={clsx(
                      "flex items-center justify-center w-3.5 h-3.5 rounded border shrink-0",
                      on ? "bg-brand-green border-brand-green text-white" : "border-slate-500",
                    )}
                  >
                    {on && <Check size={10} strokeWidth={3} />}
                  </span>
                  {o.label}
                </button>
              </div>
            );
          })}
          {selected.length > 0 && (
            <div className="border-t border-surface-border mt-1 pt-1">
              <button
                type="button"
                onClick={() => onChange([])}
                className="w-full px-3 py-1.5 text-xs text-left text-slate-400 hover:text-slate-200 hover:bg-surface-hover"
              >
                Clear — show {allLabel.toLowerCase()}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
