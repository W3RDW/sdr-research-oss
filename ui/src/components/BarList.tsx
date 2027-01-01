import { Fragment } from "react";

export interface BarRow {
  key: string;
  label: string;
  value: number;
  detail?: string;
  color?: string;
}

/** Labeled horizontal bars that share one scale. */
export function BarList({ rows, labels }: { rows: BarRow[]; labels?: [string, string, string] }) {
  const max = Math.max(...rows.map((row) => row.value), 1);
  return (
    <div className="grid grid-cols-[auto_minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-2 text-[13px]">
      {labels && <>
        <span className="text-ink-dim">{labels[0]}</span>
        <span className="col-span-2 text-ink-dim">{labels[1]}</span>
        <span className="text-right text-ink-dim">{labels[2]}</span>
      </>}
      {rows.map((row) => (
        <Fragment key={row.key}>
          <span>{row.label}</span>
          <span className="h-3">
            <span
              className={`block h-full min-w-0.5 rounded-r ${row.color ?? "bg-mode-voice"}`}
              style={{ width: `${(row.value / max) * 100}%` }}
            />
          </span>
          <span className="text-right font-mono tabular-nums">{row.value.toLocaleString()}</span>
          <span className="text-right font-mono tabular-nums text-ink-dim">{row.detail}</span>
        </Fragment>
      ))}
    </div>
  );
}
