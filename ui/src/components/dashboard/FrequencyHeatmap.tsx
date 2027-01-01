import { Fragment, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ActivitySeries, getActivityHeatmap } from "../../api/client";
import { FREQUENCY_GROUP_ORDER, getFrequencyGroupLabel, parseFrequencyLabelToHz } from "../../utils/frequencyGroups";

const HOURS = Array.from({ length: 24 }, (_, hour) => hour);

function seriesLink(series: ActivitySeries): string | null {
  const hz = parseFrequencyLabelToHz(series.label);
  if (hz) return `/frequency/${hz}`;
  return series.label.toLowerCase().includes("aprs") ? "/aprs" : null;
}

function Row({ series }: { series: ActivitySeries }) {
  const max = Math.max(...series.data, 1);
  const channels = series.is_grouped ? series.collapsed_labels?.length ?? 0 : 0;
  const href = seriesLink(series);
  return (
    <>
      <span className="truncate pr-2" title={series.label}>
        {channels > 0 ? `${channels.toLocaleString()} channels combined`
          : href ? <Link to={href} className="text-link hover:underline">{series.label}</Link> : series.label}
      </span>
      {series.data.map((count, hour) => (
        <span key={hour} className="h-5 rounded-sm bg-wash" title={`${series.label}, ${String(hour).padStart(2, "0")}:00 UTC: ${count.toLocaleString()}`}>
          <span className="block h-full rounded-sm bg-mode-voice" style={{ opacity: count ? 0.12 + 0.88 * (count / max) : 0 }} />
        </span>
      ))}
      <span className="text-right font-mono tabular-nums">{series.total.toLocaleString()}</span>
    </>
  );
}

export function FrequencyHeatmap() {
  const [days, setDays] = useState(7);
  const { data, isLoading, isError } = useQuery({
    queryKey: ["activity-heatmap", days],
    queryFn: () => getActivityHeatmap(days),
    staleTime: 5 * 60 * 1000,
  });
  const known = new Set<string>(FREQUENCY_GROUP_ORDER);
  const groups = FREQUENCY_GROUP_ORDER.map((group) => ({
    group,
    series: (data?.series ?? []).filter((series) => {
      const own = series.frequency_group ?? "other";
      return (known.has(own) ? own : "other") === group;
    }),
  })).filter(({ series }) => series.length > 0);

  return (
    <section>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold">When each frequency is busy</h2>
          <p className="text-[13px] text-ink-dim">Hours in UTC. Each row is shaded against its own busiest hour.</p>
        </div>
        <div className="flex overflow-hidden rounded-md border border-rule">
          {[7, 14, 30].map((option) => (
            <button key={option} type="button" aria-pressed={days === option} onClick={() => setDays(option)}
              className={`px-3 py-1.5 text-[13px] [&+&]:border-l [&+&]:border-rule ${days === option ? "bg-ink text-surface" : "hover:bg-wash"}`}>
              {option} days
            </button>
          ))}
        </div>
      </div>
      {isLoading ? <p role="status" className="py-8 text-sm text-ink-dim">Loading frequency history…</p>
        : isError ? <p role="alert" className="text-sm text-warn">Frequency history unavailable.</p>
          : groups.length === 0 ? <p className="py-4 text-sm text-ink-dim">No frequency activity in this period.</p>
            : (
              <div className="overflow-x-auto">
                <div className="grid min-w-[640px] grid-cols-[180px_repeat(24,minmax(0,1fr))_64px] items-center gap-0.5 text-[13px]">
                  <span />
                  {HOURS.map((hour) => (
                    <span key={hour} className="font-mono text-[11px] text-ink-dim">{hour % 6 === 0 ? String(hour).padStart(2, "0") : ""}</span>
                  ))}
                  <span className="text-right text-ink-dim">Total</span>
                  {groups.map(({ group, series }) => (
                    <Fragment key={group}>
                      <h3 className="col-span-full pt-2 font-semibold">{getFrequencyGroupLabel(group)}</h3>
                      {series.map((entry) => <Row key={entry.label} series={entry} />)}
                    </Fragment>
                  ))}
                </div>
              </div>
            )}
    </section>
  );
}
