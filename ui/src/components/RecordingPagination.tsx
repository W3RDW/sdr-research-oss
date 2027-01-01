import type { BrowseResponse } from "../api/client";

interface Props {
  page: number;
  data?: BrowseResponse;
  onPageChange: (page: number) => void;
}

export function RecordingPagination({ page, data, onPageChange }: Props) {
  if (page === 1 && !data?.has_more) return null;
  const pages = data?.total != null ? Math.ceil(data.total / data.limit) : null;
  const button = "px-3 py-2 rounded bg-gray-700 hover:bg-gray-600 disabled:opacity-40 disabled:cursor-not-allowed";
  return (
    <nav aria-label="Recording pages" className="flex items-center justify-between py-3 text-sm text-gray-400">
      <button className={button} disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
        Previous
      </button>
      <span>
        {data?.items.length === 0 ? `No results on page ${page}` : `Page ${page}`}
        {pages != null && pages >= page && ` of ${pages}`}
      </span>
      <button className={button} disabled={!data?.has_more} onClick={() => onPageChange(page + 1)}>
        Next
      </button>
    </nav>
  );
}
