import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { browseFiles } from "../api/client";
import { formatDateTime } from "../utils/time";

export default function WeatherRadioPage() {
  const [params] = useSearchParams();
  const requested = Number(params.get("page"));
  const page = Number.isSafeInteger(requested) && requested > 0 ? requested : 1;
  const broadcasts = useQuery({
    queryKey: ["weather-radio-history", page],
    queryFn: ({ signal }) => browseFiles({
      mode: "voice", weather_only: true, include_preview: true, include_total: false,
      frequency_min: 162397000, frequency_max: 162553000, page, limit: 25,
    }, signal),
    refetchInterval: page === 1 ? 60_000 : false,
  });

  return (
    <section className="mx-auto max-w-4xl">
      <Link className="text-sm text-green-400 hover:underline" to="/weather">&larr; Weather &amp; warnings</Link>
      <h1 className="mt-3 text-2xl font-bold">NOAA Weather Radio</h1>
      <p className="mt-1 mb-5 text-sm text-gray-400">
        Recorded broadcasts and automatic transcripts. Scans can miss alerts. Check official warnings for safety.
      </p>
      {broadcasts.isError && (
        <p role="alert" className="mb-3 text-amber-300">
          Couldn’t refresh broadcasts. <button className="underline" onClick={() => void broadcasts.refetch()}>Retry</button>
        </p>
      )}
      {broadcasts.isPending && <p>Loading broadcasts…</p>}
      {broadcasts.data?.items.length === 0 && <p>No broadcasts on this page.</p>}
      <ul className="divide-y divide-gray-700">
        {broadcasts.data?.items.map((clip) => (
          <li key={clip.id}>
            <Link className="block rounded px-2 py-4 hover:bg-gray-800" to={`/player/${clip.id}`}>
              <span className="flex flex-wrap items-baseline gap-x-3">
                <span className="font-medium text-green-400">{clip.frequency_label || "Weather radio"}</span>
                <span className="text-sm text-gray-400">{formatDateTime(clip.timestamp)}</span>
              </span>
              <p className="mt-1 break-words text-sm text-gray-200">
                {clip.transcript_preview || (clip.transcript_status === "pending" ? "Transcription pending" : "Play recording")}
              </p>
            </Link>
          </li>
        ))}
      </ul>
      <nav aria-label="Broadcast history" className="mt-5 flex justify-between gap-4 text-sm text-green-400">
        {page > 1 && <Link to={`?page=${page - 1}`}>&larr; Newer broadcasts</Link>}
        {broadcasts.data?.has_more && <Link className="ml-auto" to={`?page=${page + 1}`}>Older broadcasts &rarr;</Link>}
      </nav>
    </section>
  );
}
