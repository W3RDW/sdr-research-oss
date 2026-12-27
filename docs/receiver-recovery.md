# Receiver recovery and recording retention

A fresh heartbeat means the capture process received samples. Use recording counts, decoder outcomes and the age of the newest successful result separately. Swept receivers miss activity between visits. Spare demodulator slots, the antenna and the modulation in use also limit coverage.

## Protecting audio

- The indexer leaves pending CW clips available for delayed results. A completed negative decode, including likely dot-only noise, keeps its WAV and text sidecar until ordinary retention or explicit deletion. A decoder marker does not count as a transcript. This change cannot recover previously deleted clips.
- The capture guard rejects new, unkeyed CW envelopes that stay nearly flat for at least three seconds before publication. Set `CW_STEADY_GUARD=0` when studying carriers. Fading interference can still pass. The worker uses short median windows to remove impulses before estimating Morse timing.
- Set `AUDIO_SPOOL_DIR` to a dedicated pod-local memory volume to decouple WAV writes from shared storage. The default is direct recording. With staging enabled, `AUDIO_SPOOL_MIB` defaults to 256. Leave room for active channels and receiver buffers. Reserve enough memory for both in the pod limit. Completed clips survive a container restart on the same volume. Replacing the pod loses any undelivered clips. Check for deferred writes and a full spool before maintenance. Full buffers skip new recordings and retry after five seconds.
- Allow for the longest clip plus upload delays in `INDEX_FILENAME_SLACK_SECONDS`. Very late uploads can fall outside the index window. Monitor free space, file counts and the oldest pending result after enabling retention of negative decodes.

## Receive modes

For 2 m FM SSTV, include 144.490–144.510 MHz and 145.790–145.805 MHz in the receiver's configured FM ranges where appropriate. These windows permit recordings up to 300 seconds and admit louder signals with at least half a second of energy concentrated in SSTV tones. This is a candidate filter. Only a decoded image confirms reception. The watcher snapshots completed WAVs from the voice inbox and publishes images atomically. The adjacent APRS channel remains separate. SSB needs a suitable demodulator and dwell time.

APRS-IS uses its own ingest counter. The RF counter excludes internet packets and failed decodes. Older records without a source are labeled unknown. Map history is a limited sample of reported fixes, with no interpolated route.

## Local speech recognition

The voice worker uses Whisper by default. Set `TRANSCRIPTION_BASE_URL` to the local adapter's OpenAI-compatible base URL ending in `/v1` to select Nemotron. Set `TRANSCRIPTION_API_KEY` through the secret store. The adapter must return a JSON array named `segments` containing text fields. The worker submits one WAV per request and accepts loopback, private IPv4 and IPv6 ULA destinations. Redirects and environment proxies are disabled.

- `TRANSCRIBE_BACKEND` explicitly selects `nemotron` or `whisper`. `TRANSCRIPTION_MODEL` defaults to `nemotron-transcribe`.
- Failed requests leave retry markers. `TRANSCRIPTION_RETRY_SEC` defaults to 300. A rejected clip does not block later work. For optional offline fallback set `NEMOTRON_FALLBACK_WHISPER=true` only after installing and caching the model on the worker. For CPU use `WHISPER_DEVICE=cpu` and `WHISPER_COMPUTE_TYPE=int8`.
- A sibling `.asr.json` records the model, backend, fallback reason when applicable and transcript SHA-256. Verify the digest against the original text file before displaying provenance. Local LLM tags are derived metadata. Negative decoder results skip tagging, and model reasoning is never used as transcript text.

## Health checks

Set `WORKER_HEARTBEAT_PATH` on the CW, voice and SSTV workers to a writable, container-local file. Its modification time tracks loop progress, including quiet scans. Set liveness thresholds longer than the slowest allowed inference or image decode. A fresh loop alone cannot prove that its dependencies are working. Track transport errors, backlog age and successful results as well.

See the [watchdog](../watchdog/README.md) for restart limits. Use synthetic signals and a mock adapter before deployment. Verify deployed ConfigMap scripts and image digests, then check fresh sample heartbeats and newly indexed artifacts per band without opening private audio.

## Slow CW directory scans

Staged receivers clean up incomplete local files on startup. They skip shared archive listings, because an NFS directory read can delay the rename that publishes a completed clip. A retry copies over its own destination part. Losing the pod before delivery can leave an incomplete remote part, which is ignored by the decoder and indexer.

The CW worker reads the audio directory incrementally and checks matching text files individually. Unseen clips from the past hour take priority as their directory entries arrive. Each pass also checks up to 64 older or previously completed clips for late delivery or manual retries. Progress during a scan means directory entries are arriving. Check published clips, completed decodes and indexed results separately.
