"use client";
/**
 * FarmerMessagePreview — the Khmer Telegram message the farm owner gets each
 * Monday, shown to the team before it goes out. Closed by default and only
 * fetched when opened: it is for checking the wording, not daily reading.
 */
import { useState } from "react";
import useSWR from "swr";
import { MessageCircle } from "lucide-react";

import { swrFetcher } from "@/lib/api";

interface Preview {
  farm:           string;
  text:           string;
  check_tank_text: string;
  owner_chat_set: boolean;
  will_send:      boolean;
  enabled:        boolean;
  send_hour:      number;
}

/** Telegram legacy Markdown: *bold*. Nothing else is used in this message. */
function TelegramText({ text }: { text: string }) {
  return (
    <>
      {text.split("\n").map((line, i) => (
        <p key={i} className="min-h-[1em]">
          {line.split("*").map((part, j) =>
            j % 2 ? <strong key={j} className="font-semibold">{part}</strong> : <span key={j}>{part}</span>)}
        </p>
      ))}
    </>
  );
}

function Bubble({ caption, text }: { caption: string; text: string }) {
  return (
    <div className="max-w-sm">
      <p className="text-xs font-medium text-slate-400 mb-1.5">{caption}</p>
      <div lang="km" className="rounded-2xl rounded-tl-sm bg-surface-hover ring-1 ring-surface-border px-4 py-3 text-[15px] leading-relaxed text-slate-100">
        <TelegramText text={text} />
      </div>
    </div>
  );
}

export default function FarmerMessagePreview({ farm }: { farm: string }) {
  const [open, setOpen] = useState(false);
  const { data, error } = useSWR<Preview>(
    open ? `/api/notifications/farmer-weekly-preview?farm=${farm}` : null,
    swrFetcher, { revalidateOnFocus: false },
  );

  const status = !data ? null
    : !data.enabled ? "The weekly owner message is switched off (FARMER_WEEKLY_ENABLED)."
      : !data.owner_chat_set ? `Not sent yet: no owner chat is set for this farm (TELEGRAM_OWNER_CHAT_${farm.toUpperCase()}).`
        : !data.will_send ? "Would not be sent this week: the farm sent no data, which is for the team to fix."
          : `Sent every Monday at ${String(data.send_hour).padStart(2, "0")}:00 to the farm owner.`;

  return (
    <details
      className="mt-5 rounded-lg border border-surface-border"
      onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
    >
      <summary className="flex items-center gap-2 cursor-pointer select-none px-4 py-2.5 text-sm text-slate-300 hover:text-slate-100">
        <MessageCircle size={14} className="text-slate-400" />
        What the farm owner gets on Telegram (Khmer, 2 messages)
      </summary>
      <div className="px-4 pb-4">
        <p className="text-xs text-slate-500 mb-3">
          Only what the owner can act on: going to check the water tank. Problems the team
          handles are left out. {status}
        </p>
        {error ? (
          <p className="text-sm text-slate-400">Could not load the preview.</p>
        ) : !data ? (
          <div className="h-48 max-w-sm rounded-2xl bg-surface-hover animate-pulse" />
        ) : (
          <div className="grid gap-5 md:grid-cols-2 items-start">
            <Bubble
              caption="Every Monday: the 7 days up to yesterday"
              text={data.text}
            />
            <Bubble
              caption="Straight away, when the system thinks the tank is empty (again after 3 days if the pump is still off)"
              text={data.check_tank_text}
            />
          </div>
        )}
      </div>
    </details>
  );
}
