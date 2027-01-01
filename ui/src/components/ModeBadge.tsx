import { getMode } from "../utils/modes";

export function ModeBadge({ mode }: { mode: string }) {
  const { label, color } = getMode(mode);
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-xs font-medium text-ink">
      <span className={`h-2.5 w-2.5 shrink-0 rounded-sm ${color}`} />
      {label}
    </span>
  );
}
