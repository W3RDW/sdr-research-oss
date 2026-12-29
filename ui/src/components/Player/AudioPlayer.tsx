import { useEffect, useRef, useState } from "react";
import { fetchPlayback, type Playback } from "./playback";
import WaveSurfer from "wavesurfer.js";
import SpectrogramPlugin from "wavesurfer.js/dist/plugins/spectrogram";

interface AudioPlayerProps {
  src: string;
  cw: boolean;
  onTimeUpdate?: (time: number) => void;
  showSpectrogram?: boolean;
}

const SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0];
const LOAD_TIMEOUT_MS = 30_000;

function AudioPlayer(props: AudioPlayerProps) {
  const [attempt, setAttempt] = useState(0);
  // A retry or navigation owns a fresh request, timeout and player.
  return <Clip key={`${props.src}-${props.cw}-${attempt}`} {...props} retry={() => setAttempt(n => n + 1)} />;
}

function Clip({ src, cw, retry, onTimeUpdate, showSpectrogram }: AudioPlayerProps & { retry: () => void }) {
  const [audio, setAudio] = useState<Playback>();
  const [tone, setTone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const request = new AbortController();
    const timeout = setTimeout(() => {
      request.abort();
      setError("Audio loading timed out. The file may be unavailable.");
    }, LOAD_TIMEOUT_MS);
    fetchPlayback(src, cw, request.signal).then(
      (result) => { if (!request.signal.aborted) setAudio(result); },
      (reason) => { if (!request.signal.aborted) setError(String(reason)); },
    ).finally(() => clearTimeout(timeout));

    return () => {
      clearTimeout(timeout);
      request.abort();
    };
  }, [src, cw]);

  if (error) {
    return (
      <div role="alert" className="text-red-300 bg-red-900/50 border border-red-700 rounded p-3 flex flex-wrap items-center gap-3">
        <span className="flex-1 text-sm">{error}</span>
        <button onClick={retry} className="px-3 py-1 bg-red-700 hover:bg-red-600 rounded text-sm text-white">
          Retry
        </button>
        <a href={src} download className="px-3 py-1 bg-gray-700 hover:bg-gray-600 rounded text-sm text-white">
          Download
        </a>
      </div>
    );
  }
  if (!audio) return <div role="status" className="text-gray-400 text-sm">Loading audio…</div>;

  return (
    <>
      {audio.tone && (
        <div className="mb-3 text-sm">
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input type="checkbox" checked={tone} onChange={e => setTone(e.target.checked)} />
            Listen with a 700 Hz CW tone
          </label>
          <p className="text-xs text-gray-400">The original stores signal strength and may sound silent. This tone follows the recorded level, including noise. Downloads stay unchanged.</p>
        </div>
      )}
      <PlaybackControls
        key={String(tone)}
        blob={tone && audio.tone ? audio.tone : audio.original}
        onTimeUpdate={onTimeUpdate}
        showSpectrogram={showSpectrogram}
        onError={setError}
      />
    </>
  );
}

function PlaybackControls({ blob, onTimeUpdate, showSpectrogram, onError }: {
  blob: Blob;
  onTimeUpdate?: (time: number) => void;
  showSpectrogram?: boolean;
  onError: (message: string) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const spectrogramRef = useRef<HTMLDivElement>(null);
  const wavesurferRef = useRef<WaveSurfer | null>(null);
  const spectrogramPluginRef = useRef<SpectrogramPlugin | null>(null);
  // Keep event listeners current without rebuilding WaveSurfer mid-playback.
  const onTimeUpdateRef = useRef(onTimeUpdate);
  onTimeUpdateRef.current = onTimeUpdate;
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [isReady, setIsReady] = useState(false);
  const [speed, setSpeed] = useState(1.0);

  // Register / destroy the spectrogram plugin when the toggle changes
  useEffect(() => {
    const ws = wavesurferRef.current;
    if (!ws || !isReady) return;

    if (showSpectrogram && spectrogramRef.current) {
      // Only register if not already active
      if (!spectrogramPluginRef.current) {
        const sp = ws.registerPlugin(
          SpectrogramPlugin.create({
            container: spectrogramRef.current,
            labels: true,
            labelsColor: "#9ca3af",
            labelsHzColor: "#6b7280",
            labelsBackground: "rgba(17,24,39,0.75)",
            height: 150,
            fftSamples: 512,
            windowFunc: "hann",
            colorMap: "roseus",
            splitChannels: false,
          })
        );
        spectrogramPluginRef.current = sp;
      }
    } else {
      // Destroy if active
      if (spectrogramPluginRef.current) {
        spectrogramPluginRef.current.destroy();
        spectrogramPluginRef.current = null;
      }
    }
  }, [showSpectrogram, isReady]);

  useEffect(() => {
    if (!containerRef.current) return;
    let disposed = false;
    onTimeUpdateRef.current?.(0);
    // WaveSurfer derives both plots from the same local blob used for playback.
    const wavesurfer = WaveSurfer.create({
      container: containerRef.current,
      waveColor: "#4ade80",
      progressColor: "#22c55e",
      cursorColor: "#ffffff",
      barWidth: 2,
      barGap: 1,
      barRadius: 2,
      height: 100,
      normalize: true,
    });

    const timeout = setTimeout(() => {
      if (!disposed) onError("Audio decoding timed out.");
    }, LOAD_TIMEOUT_MS);

    wavesurfer.on("ready", () => {
      if (disposed) return;
      clearTimeout(timeout);
      setDuration(wavesurfer.getDuration());
      setIsReady(true);
    });

    wavesurfer.on("error", (err) => {
      if (!disposed) onError(`Failed to load audio: ${err.message}`);
    });

    wavesurfer.on("audioprocess", () => {
      const time = wavesurfer.getCurrentTime();
      setCurrentTime(time);
      onTimeUpdateRef.current?.(time);
    });

    wavesurfer.on("seeking", () => {
      const time = wavesurfer.getCurrentTime();
      setCurrentTime(time);
      onTimeUpdateRef.current?.(time);
    });

    wavesurfer.on("play", () => setIsPlaying(true));
    wavesurfer.on("pause", () => setIsPlaying(false));
    wavesurfer.on("finish", () => setIsPlaying(false));

    wavesurferRef.current = wavesurfer;
    // WaveSurfer also emits the error event above on rejection.
    void wavesurfer.loadBlob(blob).catch(() => {});

    return () => {
      disposed = true;
      clearTimeout(timeout);
      spectrogramPluginRef.current = null;
      wavesurferRef.current = null;
      wavesurfer.destroy();
    };
  }, [blob, onError]);

  const togglePlay = () => {
    const player = wavesurferRef.current;
    player?.playPause().catch(() => {
      if (player === wavesurferRef.current) onError("Playback failed. Try again or download the original.");
    });
  };

  const skip = (seconds: number) => {
    if (wavesurferRef.current) {
      const newTime = Math.max(
        0,
        Math.min(duration, currentTime + seconds)
      );
      wavesurferRef.current.seekTo(newTime / duration);
    }
  };

  const handleSpeedChange = (newSpeed: number) => {
    setSpeed(newSpeed);
    wavesurferRef.current?.setPlaybackRate(newSpeed);
  };

  const formatTime = (seconds: number): string => {
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs.toString().padStart(2, "0")}`;
  };

  return (
    <div>
      <div
        ref={containerRef}
        className="bg-gray-900 rounded mb-4 cursor-pointer"
      />

      {/* Spectrogram rendered by WaveSurfer plugin — synced cursor automatically */}
      <div
        ref={spectrogramRef}
        className={`bg-gray-900 rounded mb-4 overflow-hidden transition-all duration-300 ${
          showSpectrogram ? "max-h-[300px] opacity-100" : "max-h-0 opacity-0"
        }`}
      />

      {!isReady && (
        <div role="status" className="text-gray-400 text-sm mb-4">Preparing audio…</div>
      )}

      <div className="flex items-center gap-4 flex-wrap">
        <div className="flex items-center gap-2">
          <button
            onClick={() => skip(-10)}
            disabled={!isReady}
            className="p-2 bg-gray-700 rounded hover:bg-gray-600 disabled:opacity-50"
            title="Back 10s"
          >
            <svg
              className="w-5 h-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M12.066 11.2a1 1 0 000 1.6l5.334 4A1 1 0 0019 16V8a1 1 0 00-1.6-.8l-5.334 4zM4.066 11.2a1 1 0 000 1.6l5.334 4A1 1 0 0011 16V8a1 1 0 00-1.6-.8l-5.334 4z"
              />
            </svg>
          </button>

          <button
            onClick={togglePlay}
            aria-label={isPlaying ? "Pause" : "Play"}
            disabled={!isReady}
            className="p-3 bg-green-600 rounded-full hover:bg-green-500 disabled:opacity-50"
          >
            {isPlaying ? (
              <svg
                className="w-6 h-6"
                fill="currentColor"
                viewBox="0 0 24 24"
              >
                <path d="M6 4h4v16H6V4zm8 0h4v16h-4V4z" />
              </svg>
            ) : (
              <svg
                className="w-6 h-6"
                fill="currentColor"
                viewBox="0 0 24 24"
              >
                <path d="M8 5v14l11-7z" />
              </svg>
            )}
          </button>

          <button
            onClick={() => skip(10)}
            disabled={!isReady}
            className="p-2 bg-gray-700 rounded hover:bg-gray-600 disabled:opacity-50"
            title="Forward 10s"
          >
            <svg
              className="w-5 h-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M11.933 12.8a1 1 0 000-1.6L6.6 7.2A1 1 0 005 8v8a1 1 0 001.6.8l5.333-4zM19.933 12.8a1 1 0 000-1.6l-5.333-4A1 1 0 0013 8v8a1 1 0 001.6.8l5.333-4z"
              />
            </svg>
          </button>
        </div>

        <div className="flex-1 text-sm text-gray-400">
          {formatTime(currentTime)} / {formatTime(duration)}
        </div>

        {/* Speed control */}
        <div className="flex items-center gap-1">
          <span className="text-xs text-gray-500 mr-1">Speed:</span>
          {SPEEDS.map((s) => (
            <button
              key={s}
              onClick={() => handleSpeedChange(s)}
              disabled={!isReady}
              className={`px-2 py-0.5 rounded text-xs font-mono disabled:opacity-40 transition-colors ${
                speed === s
                  ? "bg-green-700 text-white"
                  : "bg-gray-700 text-gray-300 hover:bg-gray-600"
              }`}
            >
              {s === 1.0 ? "1\u00d7" : `${s}\u00d7`}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

export default AudioPlayer;
