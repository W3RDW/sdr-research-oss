import { useCallback, useEffect, useRef, useState } from "react";
import { getStreamUrl, Recording } from "../api/client";
import { fetchPlayback } from "../components/Player/playback";

type PlayerState = { id: number | null; status: "idle" | "loading" | "playing" | "error" };
const IDLE: PlayerState = { id: null, status: "idle" };

/** Plays one clip at a time without leaving the page. */
export function useClipPlayer() {
  const [state, setState] = useState<PlayerState>(IDLE);
  const stopRef = useRef<() => void>(() => {});

  const stop = useCallback(() => {
    stopRef.current();
    stopRef.current = () => {};
    setState(IDLE);
  }, []);
  useEffect(() => () => stopRef.current(), []);

  const play = useCallback((rec: Recording) => {
    stopRef.current();
    const audio = new Audio();
    const abort = new AbortController();
    let objectUrl: string | undefined;
    stopRef.current = () => {
      abort.abort();
      audio.pause();
      audio.removeAttribute("src");
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
    const update = (status: PlayerState["status"]) => {
      if (!abort.signal.aborted) setState({ id: rec.id, status });
    };
    audio.onplaying = () => update("playing");
    audio.onended = () => { if (!abort.signal.aborted) setState(IDLE); };
    audio.onerror = () => update("error");
    update("loading");

    const start = async () => {
      if (rec.mode === "cw") {
        // CW is stored as a silent envelope. Turn it into a tone first.
        const clip = await fetchPlayback(getStreamUrl(rec.id), true, abort.signal);
        objectUrl = URL.createObjectURL(clip.tone ?? clip.original);
        audio.src = objectUrl;
      } else {
        audio.src = getStreamUrl(rec.id);
      }
      await audio.play();
    };
    start().catch(() => update("error"));
  }, []);

  return { ...state, play, stop };
}

export type ClipPlayer = ReturnType<typeof useClipPlayer>;
