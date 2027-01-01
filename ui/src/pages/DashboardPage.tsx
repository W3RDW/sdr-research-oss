import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  browseFiles,
  buildEventStreamUrl,
  getRecentAudio,
  getSdrHealth,
  getSpotStats,
  getStats,
  listAprsStations,
  RecentAudio,
  Recording,
  SdrHealth,
  SpotStats,
  StatsResponse,
} from "../api/client";
import { BarList } from "../components/BarList";
import { ActivityScope } from "../components/dashboard/ActivityScope";
import { FrequencyHeatmap } from "../components/dashboard/FrequencyHeatmap";
import { ClipPlayer, useClipPlayer } from "../hooks/useClipPlayer";
import { formatDuration } from "../utils/format";
import { getMode } from "../utils/modes";
import { clipName, clipText, formatMHz, outsideScope } from "../utils/recordings";
import { formatAgo, formatShortTime, formatTime, toUtcDate, TZ } from "../utils/time";

type Feed = "voice" | "cw" | "text";
const FEEDS: { key: Feed; label: string; empty: string }[] = [
  { key: "voice", label: "Voice", empty: "No voice clips outside Weather Radio in the last 24 hours." },
  { key: "cw", label: "CW", empty: "No CW clips in the last 24 hours." },
  { key: "text", label: "With text", empty: "No readable transcripts outside Weather Radio in the last 24 hours." },
];
const FEED_PREVIEW = 8;

const RECEIVERS = [
  { band: "2m", name: "2 m", coverage: "144–148 MHz", source: "airspy-2m" },
  { band: "70cm", name: "VHF / UHF scanner", coverage: "Swept coverage", source: "rtl-70cm" },
  { band: "hf-rtl", name: "HF / 6 m scanner", coverage: "Swept coverage", source: "rtl-hf" },
] as const;
type Receiver = (typeof RECEIVERS)[number];

const WIDTH = "mx-auto w-full max-w-7xl px-4";

// ── Data ─────────────────────────────────────────────────────────────

function useReceiverHealth(band: Receiver["band"]) {
  return useQuery({
    queryKey: ["sdr-health", band],
    queryFn: () => getSdrHealth(band),
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}

/** The API stores naive UTC times, so send one without a zone suffix. */
const anHourAgo = () => new Date(Date.now() - 3_600_000).toISOString().slice(0, 19);

function useLastHour() {
  const audio = useQuery({
    queryKey: ["last-hour", "audio"],
    queryFn: ({ signal }) => browseFiles({
      audio_only: true, date_from: anHourAgo(), include_preview: true, include_total: false, limit: 500,
    }, signal),
    refetchInterval: 60_000,
  });
  // The frequency bounds leave out internet reports, which have no frequency.
  const aprs = useQuery({
    queryKey: ["last-hour", "aprs"],
    queryFn: ({ signal }) => browseFiles({
      mode: "aprs", frequency_min: 144_000_000, frequency_max: 148_000_000,
      date_from: anHourAgo(), include_total: false, limit: 500,
    }, signal),
    refetchInterval: 60_000,
  });
  return { audio, aprs };
}

function useVoiceUpdates() {
  const [connected, setConnected] = useState(false);
  const queryClient = useQueryClient();
  useEffect(() => {
    const es = new EventSource(buildEventStreamUrl({ mode: "voice", include_updates: true }));
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    es.onmessage = () => {
      void queryClient.invalidateQueries({ queryKey: ["recent-recordings"] });
      void queryClient.invalidateQueries({ queryKey: ["last-hour", "audio"] });
    };
    return () => es.close();
  }, [queryClient]);
  return connected;
}

function useNow(intervalMs: number) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

const startedAt = (rec: Recording) => (rec.timestamp ? toUtcDate(rec.timestamp).getTime() : 0);

// ── Receivers ────────────────────────────────────────────────────────

function receiverStatus(health: SdrHealth | undefined, isLoading: boolean) {
  if (isLoading) return "Checking…";
  if (!health) return "Unavailable";
  if (!health.healthy) return "Stale or offline";
  if (health.source === "heartbeat") return "Receiving samples";
  return health.source === "pod" ? "Pod ready" : "Recent file";
}

function ReceiverStatus({ receiver }: { receiver: Receiver }) {
  const { data: health, isLoading } = useReceiverHealth(receiver.band);
  const dot = health?.healthy ? "bg-scope-good" : isLoading ? "bg-scope-dim" : "border-2 border-scope-warn";
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 px-4 py-2.5 text-[13px] lg:justify-start">
      <span className="font-semibold">
        <span className={`mr-2 inline-block h-2 w-2 rounded-full ${dot}`} />
        {receiver.name}
      </span>
      <span className="text-scope-dim">
        {receiverStatus(health, isLoading)}
        {health?.last_seen_seconds != null && `, ${formatAgo(health.last_seen_seconds)}`}
      </span>
    </div>
  );
}

function ReceiverToday({ receiver, audio }: { receiver: Receiver; audio: RecentAudio | undefined }) {
  const { data: health } = useReceiverHealth(receiver.band);
  const clips = audio?.by_source[receiver.source];
  const attempts = health?.healthy && health.source === "heartbeat" ? health.voice_attempts : undefined;
  return (
    <li className="py-3 text-[13px]">
      <div className="flex flex-wrap justify-between gap-x-3">
        <span className="font-semibold">{receiver.name}</span>
        <span className="text-ink-dim">{receiver.coverage}</span>
      </div>
      <div>
        {audio ? `Today · ${clips?.voice ?? 0} voice · ${clips?.cw ?? 0} CW${clips?.weather ? ` · ${clips.weather} weather` : ""}` : "Today · —"}
      </div>
      {attempts && (
        <div className="mt-1 text-ink-dim">
          <div>Amateur voice since receiver restart</div>
          <div>{`${attempts.queued} queued · ${attempts.noise} filtered as noise · ${attempts.short} too short`}</div>
          {attempts.failed > 0 && <div className="text-warn">{attempts.failed} capture failures</div>}
        </div>
      )}
    </li>
  );
}

// ── Readout ──────────────────────────────────────────────────────────

function PlayButton({ rec, player, className }: { rec: Recording; player: ClipPlayer; className: string }) {
  if (rec.has_audio === false || rec.mode === "aprs") return null;
  const active = player.id === rec.id;
  const label = active && player.status === "playing" ? "Stop"
    : active && player.status === "loading" ? "Loading…"
      : `Play ${formatDuration(rec.duration_seconds)}`;
  const stops = active && player.status !== "error";
  return (
    <button type="button" className={className} onClick={() => (stops ? player.stop() : player.play(rec))}>{label}</button>
  );
}

function Readout({ rec, isLatest, now, player, message }: {
  rec: Recording | undefined;
  isLatest: boolean;
  now: number;
  player: ClipPlayer;
  message: string;
}) {
  if (!rec) {
    return (
      <div className="py-5">
        <div className="text-[13px] text-scope-dim">Last heard</div>
        <div className="font-mono text-5xl font-medium text-scope-dim lg:text-7xl">—</div>
        <p className="mt-2 text-sm text-scope-dim">{message}</p>
      </div>
    );
  }
  const heard = formatAgo((now - startedAt(rec)) / 1000);
  return (
    <div className="grid items-center gap-x-8 gap-y-3 py-5 sm:grid-cols-[auto_minmax(0,1fr)_auto]">
      <div>
        <div className="text-[13px] text-scope-dim">
          {isLatest ? "Last heard" : "Selected,"} {heard}{rec.signal_db != null && `, ${rec.signal_db.toFixed(0)} dB`}
        </div>
        <div className="whitespace-nowrap font-mono text-5xl font-medium leading-none tracking-tight sm:text-[56px] lg:text-7xl">
          {formatMHz(rec.frequency_hz)}<span className="ml-2 text-base tracking-normal text-scope-dim">MHz</span>
        </div>
      </div>
      <div className="min-w-0">
        <div className="truncate text-base font-semibold lg:text-xl">{clipName(rec)}</div>
        <p className="line-clamp-2 break-words text-sm text-scope-dim lg:text-base">{clipText(rec)}</p>
        {player.id === rec.id && player.status === "error" && (
          <p role="alert" className="text-sm text-scope-warn">This clip couldn’t be played. Open the recording to try again.</p>
        )}
      </div>
      <div className="flex items-center gap-4 sm:flex-col sm:gap-2">
        <PlayButton rec={rec} player={player}
          className="h-11 min-w-[112px] flex-1 whitespace-nowrap rounded-lg bg-scope-ink px-4 text-sm font-semibold text-scope hover:bg-white sm:flex-none" />
        <Link to={`/player/${rec.id}`} className="text-[13px] text-scope-ink underline-offset-2 hover:underline">Open recording</Link>
      </div>
    </div>
  );
}

// ── Feed ─────────────────────────────────────────────────────────────

function FeedRow({ rec, selected, now, player, onSelect }: {
  rec: Recording;
  selected: boolean;
  now: number;
  player: ClipPlayer;
  onSelect: (rec: Recording) => void;
}) {
  return (
    <li className={`-mx-2.5 rounded-md ${selected ? "bg-wash ring-1 ring-inset ring-rule" : ""}`}>
      <button type="button" aria-pressed={selected} onClick={() => onSelect(rec)}
        className="grid w-full grid-cols-[72px_minmax(0,1fr)_auto] gap-x-3.5 rounded-md px-2.5 py-2 text-left hover:bg-wash">
        <span className="font-mono text-base font-medium tabular-nums">{formatMHz(rec.frequency_hz)}</span>
        <span className="truncate text-sm leading-6">{clipName(rec)}</span>
        <span className="text-right font-mono text-[13px] leading-6 text-ink-dim">{formatShortTime(rec.timestamp, now)}</span>
        <span className="font-mono text-[13px] text-ink-dim">{rec.signal_db != null ? `${rec.signal_db.toFixed(0)} dB` : ""}</span>
        <span className={`break-words text-[13px] text-ink-dim ${selected ? "" : "line-clamp-1"}`}>{clipText(rec)}</span>
        <span className="text-right font-mono text-[13px] text-ink-dim">{formatDuration(rec.duration_seconds)}</span>
      </button>
      {selected && (
        <div className="flex items-center gap-4 px-2.5 pb-2.5 pl-24 text-[13px]">
          <PlayButton rec={rec} player={player} className="rounded-md border border-rule bg-surface px-3 py-1 font-medium hover:border-ink-dim" />
          <Link to={`/player/${rec.id}`} className="text-link hover:underline">Open recording</Link>
        </div>
      )}
    </li>
  );
}

// ── HF spots ─────────────────────────────────────────────────────────

const wavelength = (band: string) => Number.parseFloat(band) * (band.endsWith("cm") ? 0.01 : 1) || 0;

function HfSpots({ spots, isLoading, isError }: { spots: SpotStats | undefined; isLoading: boolean; isError: boolean }) {
  if (isLoading) return <p role="status" className="text-sm text-ink-dim">Loading spots…</p>;
  if (!spots && isError) return <p role="alert" className="text-sm text-warn">Spot data unavailable.</p>;
  if (!spots || spots.total_spots === 0) {
    return <p className="text-sm text-ink-dim">No FT8/WSPR spots in the last hour. HF decoder may be offline.</p>;
  }
  const counts = new Map<string, number>();
  for (const { band, count } of spots.by_band) counts.set(band, (counts.get(band) ?? 0) + count);
  const farthest = (band: string) => Math.max(0, ...(spots.farthest ?? [])
    .filter((spot) => spot.band === band).map((spot) => spot.distance_km ?? 0));
  const rows = [...counts].sort(([a], [b]) => wavelength(b) - wavelength(a)).map(([band, value]) => {
    const km = Math.round(farthest(band));
    return { key: band, label: band, value, detail: km > 0 ? `${km.toLocaleString()} km` : "" };
  });
  const modes = Object.entries(spots.by_mode).map(([mode, count]) => `${count.toLocaleString()} ${mode.toUpperCase()}`);
  return (
    <>
      <BarList rows={rows} labels={["Band", "Spots", "Farthest"]} />
      <p className="mt-3 text-[13px] text-ink-dim">{spots.unique_callsigns.toLocaleString()} callsigns · {modes.join(" · ")}</p>
    </>
  );
}

// ── Archive ──────────────────────────────────────────────────────────

function RecordingsPerDay({ daily }: { daily: StatsResponse["daily_last_30"] }) {
  const counts = new Map(daily.map(({ date, count }) => [date, count]));
  const today = Date.now();
  const days = Array.from({ length: 30 }, (_, i) => {
    const date = new Date(today - (29 - i) * 86_400_000);
    return {
      count: counts.get(date.toISOString().slice(0, 10)) ?? 0,
      label: date.toLocaleDateString("en-US", { timeZone: "UTC", month: "short", day: "numeric" }),
    };
  });
  const max = Math.max(...days.map((day) => day.count), 1);
  return (
    <section>
      <h2 className="text-base font-semibold">Recordings per day</h2>
      <p className="mb-3 text-[13px] text-ink-dim">Last 30 days, by UTC date. Includes every mode.</p>
      <div className="flex h-36 items-end gap-0.5 border-b border-ink-dim" role="img"
        aria-label={`Recordings per day, from ${Math.min(...days.map((day) => day.count)).toLocaleString()} to ${max.toLocaleString()}`}>
        {days.map((day, i) => (
          <div key={day.label} title={`${day.label}: ${day.count.toLocaleString()}`} className="group flex h-full flex-1 items-end">
            <div className={`w-full rounded-t-sm bg-mode-voice group-hover:opacity-100 ${i === 29 ? "" : "opacity-50"}`}
              style={{ height: `${(day.count / max) * 100}%` }} />
          </div>
        ))}
      </div>
      <div className="mt-1.5 flex justify-between text-xs text-ink-dim"><span>{days[0].label}</span><span>Today so far</span></div>
    </section>
  );
}

function Archive() {
  // These queries scan the whole archive, so they only run while this is open.
  const { data: stats, isLoading, isError } = useQuery({
    queryKey: ["stats"],
    queryFn: getStats,
    retry: false,
    staleTime: 300_000,
  });
  return (
    <div className="space-y-8 pb-8">
      {isError && <p role="alert" className="text-sm text-warn">Archive statistics unavailable.</p>}
      {isLoading && <p role="status" className="text-sm text-ink-dim">Loading archive statistics…</p>}
      {stats && <>
        <p className="text-sm">
          {stats.total_recordings.toLocaleString()} archive entries · {stats.matched_to_repeater.toLocaleString()} matched to repeaters ·{" "}
          <Link className="text-link hover:underline" to="/repeaters">{stats.total_repeaters_known.toLocaleString()} known repeaters</Link>
        </p>
        <div className="grid gap-8 lg:grid-cols-[3fr_2fr]">
          <RecordingsPerDay daily={stats.daily_last_30} />
          <section>
            <h2 className="mb-3 text-base font-semibold">Recordings by mode</h2>
            <BarList rows={Object.entries(stats.by_mode).sort(([, a], [, b]) => b - a).map(([mode, value]) => {
              const share = (value / Math.max(stats.total_recordings, 1)) * 100;
              const { label, color } = getMode(mode);
              return { key: mode, label, color, value, detail: share > 0 && share < 1 ? "<1%" : `${Math.round(share)}%` };
            })} />
          </section>
        </div>
      </>}
      <FrequencyHeatmap />
    </div>
  );
}

// ── Page ─────────────────────────────────────────────────────────────

function Figure({ value, label, detail, to }: { value: string; label: string; detail?: string; to: string }) {
  return (
    <Link to={to} className="px-4 py-4 hover:bg-wash">
      <div className="text-[28px] font-semibold leading-tight">{value}</div>
      <div className="text-[13px]">{label}</div>
      <div className="text-[13px] text-ink-dim">{detail}</div>
    </Link>
  );
}

function DashboardPage() {
  const now = useNow(15_000);
  const player = useClipPlayer();
  const connected = useVoiceUpdates();
  const [selected, setSelected] = useState<Recording | null>(null);
  const [feed, setFeed] = useState<Feed>("voice");
  const [showAll, setShowAll] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  const recent = useQuery({
    queryKey: ["recent-recordings", TZ],
    queryFn: ({ signal }) => getRecentAudio(TZ, signal),
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  });
  const audio = recent.data;
  const todayAudio = recent.isError ? undefined : audio;
  const lastHour = useLastHour();
  const { data: spots1h, isLoading: spotsLoading, isError: spotsError } = useQuery({
    queryKey: ["spot-stats-1h"],
    queryFn: () => getSpotStats(1),
    refetchInterval: 60_000,
  });
  const { data: spots24h } = useQuery({
    queryKey: ["spot-stats-24h"],
    queryFn: () => getSpotStats(24),
    staleTime: 60_000,
  });
  const { data: aprs } = useQuery({
    queryKey: ["aprs-stations-1h"],
    queryFn: () => listAprsStations(1),
    staleTime: 30_000,
  });

  const hourAudio = lastHour.audio.data?.items;
  const hourAprs = lastHour.aprs.data?.items;
  const hourItems = useMemo(() => [...(hourAprs ?? []), ...(hourAudio ?? [])], [hourAprs, hourAudio]);
  const hourFailed = [
    ...(lastHour.audio.isError ? ["voice", "CW"] : []),
    ...(lastHour.aprs.isError ? ["APRS"] : []),
  ];
  const truncated = lastHour.audio.data?.has_more || lastHour.aprs.data?.has_more;
  const outside = outsideScope(hourItems.filter((rec) => now - startedAt(rec) <= 3_600_000));

  const latest = [...(audio?.feeds.voice ?? []), ...(audio?.feeds.cw ?? []), ...(hourAudio ?? [])]
    .reduce<Recording | undefined>((best, rec) => (!best || startedAt(rec) > startedAt(best) ? rec : best), undefined);
  // Prefer the refreshed copy, which may have gained a transcript.
  const current = selected
    ? [...(audio?.feeds.voice ?? []), ...(audio?.feeds.cw ?? []), ...hourItems].find((rec) => rec.id === selected.id) ?? selected
    : latest;

  const active = FEEDS.find(({ key }) => key === feed)!;
  const clips = audio?.feeds[feed] ?? [];
  const visible = showAll ? clips : clips.slice(0, FEED_PREVIEW);
  const latestText = audio?.feeds.text.find((rec) => rec.mode === feed);
  const showLatestText = feed !== "text" && latestText && !visible.some((rec) => rec.id === latestText.id);
  const todayLink = audio ? `/browse?audio=1&day=${audio.date}` : "/browse?audio=1";

  return (
    <div className="bg-surface text-ink">
      <h1 className="sr-only">Station dashboard</h1>

      <div className="bg-scope text-scope-ink">
        <div className="border-b border-scope-rule">
          <div className="mx-auto grid max-w-7xl divide-y divide-scope-rule sm:grid-cols-3 sm:divide-x sm:divide-y-0">
            {RECEIVERS.map((receiver) => <ReceiverStatus key={receiver.band} receiver={receiver} />)}
          </div>
        </div>
        <div className={`${WIDTH} pb-3`}>
          <Readout rec={current} isLatest={!selected || current?.id === latest?.id} now={now} player={player}
            message={recent.isPending ? "Loading recordings…" : recent.isError ? "The recording list didn’t load." : "Nothing in the last 24 hours."} />
          <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-scope-dim">
            <h2 className="mr-auto text-sm font-semibold text-scope-ink">Heard in the last hour</h2>
            {selected && <button type="button" className="text-scope-ink underline underline-offset-2" onClick={() => setSelected(null)}>Back to latest</button>}
            {([["Voice", "bg-scope-voice"], ["APRS", "bg-scope-aprs"], ["CW", "bg-scope-cw"]] as const).map(([label, color]) => (
              <span key={label} className="inline-flex items-center gap-1.5"><span className={`h-2.5 w-2.5 rounded-sm ${color}`} />{label}</span>
            ))}
          </div>
          <ActivityScope items={hourItems} now={now} selectedId={current?.id} onSelect={setSelected} />
          <p className="min-h-5 text-[13px] text-scope-dim">
            {hourFailed.length > 0 && <span role="alert" className="text-scope-warn">Couldn’t refresh {hourFailed.join(", ")}. </span>}
            {truncated && "Showing the newest 500 of each type. "}
            {outside > 0 && <Link to="/browse?audio=1" className="hover:underline">{outside.toLocaleString()} more on other frequencies</Link>}
          </p>
        </div>
      </div>

      <div className="border-b border-rule">
        <div className="mx-auto grid max-w-7xl lg:grid-cols-[3fr_2fr]">
          <section className="min-w-0 px-4 py-5">
            <div className="flex flex-wrap items-baseline justify-between gap-x-4">
              <h2 className="text-base font-semibold">Recordings and transcripts</h2>
              <span className="text-[13px] text-ink-dim">
                {recent.isError ? "Offline" : connected ? "Live" : "Auto-refresh"}{audio && `, updated ${formatTime(audio.as_of)}`}
              </span>
            </div>
            <div className="my-3 inline-flex overflow-hidden rounded-md border border-rule">
              {FEEDS.map(({ key, label }) => (
                <button key={key} type="button" aria-pressed={feed === key} onClick={() => { setFeed(key); setShowAll(false); }}
                  className={`px-3 py-1.5 text-[13px] [&+&]:border-l [&+&]:border-rule ${feed === key ? "bg-ink text-surface" : "hover:bg-wash"}`}>
                  {label}
                </button>
              ))}
            </div>
            {recent.isError && (
              <div role="alert" className="mb-2 text-sm text-warn">
                {audio ? "Refresh failed. Showing the last available clips." : "Recording data unavailable."}
                <button type="button" className="ml-2 underline" onClick={() => void recent.refetch()}>Retry</button>
              </div>
            )}
            {showLatestText && (
              <Link to={`/player/${latestText.id}`} className="mb-2 block rounded-md bg-wash p-3 hover:ring-1 hover:ring-rule">
                <span className="text-[13px] text-ink-dim">Recent transcript · {formatMHz(latestText.frequency_hz)} MHz · {formatShortTime(latestText.timestamp, now)}</span>
                <span className="line-clamp-3 break-words text-sm">{latestText.transcript_preview}</span>
              </Link>
            )}
            {recent.isPending && <p role="status" className="py-4 text-sm text-ink-dim">Loading recordings…</p>}
            {audio && clips.length === 0 && <p className="py-4 text-sm text-ink-dim">{active.empty}</p>}
            <ul>
              {visible.map((rec) => (
                <FeedRow key={rec.id} rec={rec} selected={rec.id === current?.id} now={now} player={player} onSelect={setSelected} />
              ))}
            </ul>
            {clips.length > FEED_PREVIEW && (
              <button type="button" className="mt-1 text-[13px] text-link hover:underline" onClick={() => setShowAll(!showAll)}>
                {showAll ? "Show fewer" : `Show ${clips.length - FEED_PREVIEW} more`}
              </button>
            )}
            <div className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-[13px] text-link [&>a:hover]:underline">
              <Link to={todayLink}>Today’s audio</Link>
              {audio && <Link to={`${todayLink}&text=1`}>Today’s transcripts</Link>}
              <Link to="/browse">All recordings</Link>
              <Link to="/weather/radio">NOAA Weather Radio</Link>
              <Link to="/weather">Weather and warnings</Link>
            </div>
          </section>

          <div className="min-w-0 border-t border-rule lg:border-l lg:border-t-0">
            <section className="px-4 py-5">
              <div className="mb-3 flex items-baseline justify-between gap-3">
                <h2 className="text-base font-semibold">HF spots, last hour</h2>
                <Link to="/spots" className="text-[13px] text-link hover:underline">Spot log</Link>
              </div>
              <HfSpots spots={spots1h} isLoading={spotsLoading} isError={spotsError} />
            </section>
            <section className="border-t border-rule px-4 py-5">
              <h2 className="text-base font-semibold">Receivers today</h2>
              <ul className="divide-y divide-rule">
                {RECEIVERS.map((receiver) => <ReceiverToday key={receiver.band} receiver={receiver} audio={todayAudio} />)}
              </ul>
            </section>
          </div>
        </div>
      </div>

      <div className="border-b border-rule">
        <div className="mx-auto grid max-w-7xl grid-cols-2 lg:grid-cols-4 lg:divide-x lg:divide-rule">
          <Figure to={todayLink} label="Recordings today" value={todayAudio?.total.toLocaleString() ?? "—"}
            detail={recent.isError ? "Unavailable" : audio ? `${audio.by_mode.voice ?? 0} voice · ${audio.by_mode.cw ?? 0} CW` : "Loading…"} />
          <Figure to="/aprs" label="APRS stations" value={aprs?.stations?.length.toLocaleString() ?? "—"} detail="Active in the last hour" />
          <Figure to="/spots" label="FT8/WSPR spots, 24 hours" value={spots24h?.total_spots.toLocaleString() ?? "—"}
            detail={spots24h ? `${spots24h.unique_callsigns.toLocaleString()} callsigns` : undefined} />
          <Figure to={`${todayLink}&pending=1`} label="Awaiting decode today" value={todayAudio?.pending.toLocaleString() ?? "—"}
            detail={recent.isError ? "Unavailable" : "Voice and CW clips"} />
        </div>
      </div>

      <div className={WIDTH}>
        <button type="button" aria-expanded={showHistory} onClick={() => setShowHistory(!showHistory)}
          className="py-5 text-sm text-link hover:underline">
          {showHistory ? "Hide" : "Show"} archive statistics and frequency history
        </button>
        {showHistory && <Archive />}
      </div>
    </div>
  );
}

export default DashboardPage;
