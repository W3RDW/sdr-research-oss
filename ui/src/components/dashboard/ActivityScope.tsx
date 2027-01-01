import { useState } from "react";
import type { Recording } from "../../api/client";
import { formatDuration } from "../../utils/format";
import { getMode } from "../../utils/modes";
import { formatMHz, inBand, SCOPE_BANDS, ScopeBand } from "../../utils/recordings";
import { formatShortTime, toUtcDate } from "../../utils/time";

const HOUR_MS = 3_600_000;
const AGES = [0, 20, 40, 60];
const COLORS: Record<string, string> = { voice: "bg-scope-voice", cw: "bg-scope-cw", aprs: "bg-scope-aprs" };

function Plot({ band, items, now, selectedId, onSelect, first }: {
  band: ScopeBand;
  items: Recording[];
  now: number;
  selectedId?: number;
  onSelect: (rec: Recording) => void;
  first: boolean;
}) {
  const [hovered, setHovered] = useState<Recording | null>(null);
  const x = (mhz: number) => ((mhz - band.low) / (band.high - band.low)) * 100;
  // A mark starts when the clip ended and extends back over its duration.
  const y = (rec: Recording) => {
    const start = (now - toUtcDate(rec.timestamp!).getTime()) / HOUR_MS;
    const end = start - (rec.duration_seconds ?? 0) / 3600;
    return { top: Math.max(0, end) * 100, height: (start - Math.max(0, end)) * 100 };
  };
  const marks = items.filter((rec) => rec.timestamp && inBand(rec, band)
    && now - toUtcDate(rec.timestamp).getTime() <= HOUR_MS);

  return (
    <div className={`min-w-0 font-mono text-[11px] text-scope-dim ${band.grow}`}>
      <div className={`mb-1.5 ${first ? "ml-12" : "ml-12 sm:ml-0"}`}>{band.label}</div>
      <div className={`relative h-44 sm:h-48 lg:h-60 ${first ? "ml-12" : "ml-12 sm:ml-0"}`}
        role="img" aria-label={`${band.label}: ${marks.length} recordings in the last hour`}>
        {AGES.map((age) => (
          <div key={age} className="absolute inset-x-0 border-t border-scope-rule" style={{ top: `${(age / 60) * 100}%` }}>
            <span className={`absolute -left-12 -top-2 ${first ? "" : "sm:hidden"}`}>{age ? `${age} min` : "now"}</span>
          </div>
        ))}
        {band.ticks.map((tick, i) => (
          <div key={tick} className="absolute inset-y-0 border-l border-scope-rule" style={{ left: `${x(tick)}%` }}>
            <span className={`absolute top-full mt-1.5 ${i === 0 ? "" : i === band.ticks.length - 1 ? "-translate-x-full" : "-translate-x-1/2"}`}>{tick}</span>
          </div>
        ))}
        {marks.map((rec) => {
          const { top, height } = y(rec);
          return (
            <span key={rec.id} onClick={() => onSelect(rec)}
              onMouseEnter={() => setHovered(rec)} onMouseLeave={() => setHovered(null)}
              className="group absolute w-6 -translate-x-1/2 cursor-pointer py-[3px]"
              style={{ left: `${x(rec.frequency_hz! / 1_000_000)}%`, top: `calc(${Math.min(top, 97)}% - 3px)`, height: `calc(${height}% + 6px)`, minHeight: 11 }}>
              <span className={`mx-auto block h-full min-h-[5px] w-3.5 rounded-sm group-hover:ring-2 group-hover:ring-white ${COLORS[rec.mode] ?? "bg-scope-dim"} ${rec.id === selectedId ? "relative z-10 ring-2 ring-white" : ""}`} />
            </span>
          );
        })}
        {hovered && (
          <div className={`pointer-events-none absolute z-20 whitespace-nowrap rounded-md border border-scope-rule bg-black/80 px-2 py-1 text-xs text-scope-ink ${x(hovered.frequency_hz! / 1_000_000) > 50 ? "-translate-x-full -ml-3" : "ml-3"}`}
            style={{ left: `${x(hovered.frequency_hz! / 1_000_000)}%`, top: `${Math.min(y(hovered).top, 80)}%` }}>
            <div>{formatMHz(hovered.frequency_hz)} MHz {getMode(hovered.mode).label}</div>
            <div>{formatShortTime(hovered.timestamp, now)}{hovered.mode !== "aprs" && `, ${formatDuration(hovered.duration_seconds)}`}</div>
          </div>
        )}
      </div>
      <div className="h-6" />
    </div>
  );
}

/** Recordings from the last hour, placed by frequency and time. */
export function ActivityScope({ items, now, selectedId, onSelect }: {
  items: Recording[];
  now: number;
  selectedId?: number;
  onSelect: (rec: Recording) => void;
}) {
  return (
    <div className="grid grid-cols-1 gap-5 sm:grid-cols-5">
      {SCOPE_BANDS.map((band, i) => (
        <Plot key={band.label} band={band} items={items} now={now} selectedId={selectedId} onSelect={onSelect} first={i === 0} />
      ))}
    </div>
  );
}
