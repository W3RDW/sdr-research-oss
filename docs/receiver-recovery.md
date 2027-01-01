# Receiver recovery and recording retention

A fresh heartbeat means the capture process received samples. Use recording counts, decoder outcomes and the age of the newest successful result separately. Swept receivers miss activity between visits. Spare demodulator slots, the antenna and the modulation in use also limit coverage.

## Protecting audio

- The indexer leaves pending CW clips available for delayed results. By default a completed negative decode, including likely dot-only noise, keeps its WAV and text sidecar until ordinary retention or explicit deletion. A decoder marker does not count as a transcript. This change cannot recover previously deleted clips.
- The capture guard rejects new, unkeyed CW envelopes that stay nearly flat for at least three seconds before publication. Set `CW_STEADY_GUARD=0` when studying carriers. Fading interference can still pass. The worker uses short median windows to remove impulses before estimating Morse timing.
- Set `AUDIO_SPOOL_DIR` to a dedicated pod-local memory volume to decouple WAV writes from shared storage. The default is direct recording. With staging enabled, `AUDIO_SPOOL_MIB` defaults to 256. Leave room for active channels and receiver buffers. Reserve enough memory for both in the pod limit. Completed clips survive a container restart on the same volume. Replacing the pod loses any undelivered clips. Check for deferred writes and a full spool before maintenance. Full buffers skip new recordings and retry after five seconds.
- Allow for the longest clip plus upload delays in `INDEX_FILENAME_SLACK_SECONDS`. Very late uploads can fall outside the index window. Monitor free space, file counts and the oldest pending result after enabling retention of negative decodes.

## Optional cleanup of empty results

Setting `AUTO_DELETE_EMPTY_DECODES=true` **permanently deletes matching recordings throughout the existing archive and on new captures**. It defaults to false. Keep the older, broader `AUTO_DELETE_NO_SPEECH` option off for exact matching.

The rule follows the player labels “No speech detected” for voice (`[no speech detected]` or `[blank_audio]`) and “No decodable CW” for Morse (`[no decodable cw]`, including dot noise normalized to this result). It removes the recording row, WAV, text and companion files. APRS, pending results, decoder errors and other modes are excluded. Conflicting sidecars and queued retries defer cleanup. Independent weather alerts and SSTV images retain their own lifetimes.

A background worker waits at least two minutes after indexing, gives unchecked weather clips up to a day for SAME processing, and visits the archive newest first in small batches. It revisits recent recordings during the sweep and repeats the archive pass after six hours. Deleted clips require a backup to restore.

Run one worker. Enable the setting in a single API process with write access, or leave it disabled there and run `python -m app.services.empty_decodes` with the setting enabled in a separate container using the API image. The separate worker needs database access, the matching voice and CW audio and text directories, read access to weather results, and shared waveform and spectrogram caches. It does not need the APRS directories. The worker logs aggregate removal and file error counts every 30 seconds. Set `EMPTY_DECODE_HEARTBEAT_PATH` to a writable local path to track progress. In the API process the counters are also available as `sdr_indexer_files_deleted_total` with reasons `empty_voice` and `empty_cw`. To stop cleanup, remove the separate worker or disable the setting and restart the API.

## Age limit for weather radio

Set `WEATHER_RETENTION_DAYS` to **permanently delete** NOAA weather radio older than that many days: voice broadcasts on the seven weather channels, SAME alerts, their text and companion files, and the recording rows. It defaults to 0, which leaves weather under `RETENTION_DAYS` and `RETENTION_MODE_DAYS`. Ages come from the file name and the recording time. The check runs every hour in the `app.services.empty_decodes` worker, which then needs write access to the weather results (`text/eas`) too. It does not run in the API process.

## Receive modes

For 2 m FM SSTV, include 144.490–144.510 MHz and 145.790–145.805 MHz in the receiver's configured FM ranges where appropriate. These windows permit recordings up to 300 seconds and admit louder signals with at least half a second of energy concentrated in SSTV tones. This is a candidate filter. Only a decoded image confirms reception. The watcher snapshots completed WAVs from the voice inbox and publishes images atomically. The adjacent APRS channel remains separate. SSB needs a suitable demodulator and dwell time.

APRS-IS uses its own ingest counter. The RF counter excludes internet packets and failed decodes. Older records without a source are labeled unknown. Map history is a limited sample of reported fixes, with no interpolated route.

## Local speech recognition

The voice worker uses Whisper by default. Set `TRANSCRIPTION_BASE_URL` to the local adapter's OpenAI-compatible base URL ending in `/v1` to select Nemotron. Set `TRANSCRIPTION_API_KEY` through the secret store. The adapter must return a JSON array named `segments` containing text fields. The worker submits one WAV per request and accepts loopback, private IPv4 and IPv6 ULA destinations. Redirects and environment proxies are disabled.

- `TRANSCRIBE_BACKEND` explicitly selects `nemotron` or `whisper`. `TRANSCRIPTION_MODEL` defaults to `nemotron-transcribe`.
- On a shared GPU, set `NEMOTRON_REQUIRE_READY=true` to check the adapter's `/health` before uploading. Only a ready, idle model receives audio. This reduces cold starts. The check cannot reserve the model against a concurrent shutdown.
- Set `SPEACHES_BASE_URL` to a trusted local Speaches `/v1` endpoint for Whisper fallback. The default `SPEACHES_MODEL` is `deepdml/faster-whisper-large-v3-turbo-ct2`. Use a cached model. Neither the check nor the fallback receives the Nemotron key. This fallback takes precedence over in-process Whisper. It also runs voice activity detection on FM clips with zero speech-band frames. If Speaches fails, the worker keeps the retry marker.
- With Speaches configured, USB and LSB captures with at least eight seconds of active signal get a second local pass when Nemotron returns at most one word. Matching words are kept. A longer Whisper result with at least two distinct words can replace sparse text after the usual voice activity and confidence checks. An unresolved disagreement is marked `[unconfirmed speech]` so the clip stays available for review under normal retention. Only two empty results use the silence marker on this path.
- Failed requests leave retry markers. `TRANSCRIPTION_RETRY_SEC` defaults to 300. A rejected clip does not block later work. For optional offline fallback set `NEMOTRON_FALLBACK_WHISPER=true` only after installing and caching the model on the worker. For CPU use `WHISPER_DEVICE=cpu` and `WHISPER_COMPUTE_TYPE=int8`.
- A sibling `.asr.json` records the model, backend, fallback reason when applicable and transcript SHA-256. Verify the digest against the original text file before displaying provenance. Local LLM tags are derived metadata. Negative decoder results skip tagging, and model reasoning is never used as transcript text.

## Health checks

Set `WORKER_HEARTBEAT_PATH` on the CW, voice and SSTV workers to a writable, container-local file. Its modification time tracks loop progress, including quiet scans. Set liveness thresholds longer than the slowest allowed inference or image decode. A fresh loop alone cannot prove that its dependencies are working. Track transport errors, backlog age and successful results as well.

See the [watchdog](../watchdog/README.md) for restart limits. Use synthetic signals and a mock adapter before deployment. Verify deployed ConfigMap scripts and image digests, then check fresh sample heartbeats and newly indexed artifacts per band without opening private audio.

## Slow CW directory scans

When `CW_CAPTURE_IDS` lists the staged receivers, their heartbeats announce up to 96 completed CW files each. The decoder reads those files directly. The indexer takes batches of up to 32, prioritizes unseen names, and checks delayed uploads even when their capture timestamps predate the last directory scan.

With fresh announcements the decoder waits five minutes before its first archive scan and the indexer waits fifteen. Both wait thirty minutes after a scan finishes before starting another. This gives uploads time to complete on shares where listing a large directory delays renames. Missing or stale announcements allow an immediate initial scan and reduce the cooldown to one minute. A manual retry or missed announcement may need to wait for the next full scan.

Staged receivers clean up incomplete local files on startup. They skip shared archive listings, because an NFS directory read can delay the rename that publishes a completed clip. A retry copies over its own destination part. Losing the pod before delivery can leave an incomplete remote part, which is ignored by the decoder and indexer.

Each audio destination has a separate publisher. A blocked CW write leaves the voice publisher free to deliver to its own directory. The publishers share one staging limit. A full staging area or a stall affecting the entire mount can still interrupt delivery.

The CW worker reads the audio directory incrementally and checks matching text files individually. Unseen clips from the past hour take priority as their directory entries arrive. Each pass also checks up to 64 older or previously completed clips for late delivery or manual retries. Progress during a scan means directory entries are arriving. Check published clips, completed decodes and indexed results separately.

The API keeps at most one CW directory read in progress. When it takes longer than half a second, the indexer picks up the result on a later pass. As directory entries arrive, the reader queues up to 256 WAV names from the last hour. Each cycle can start one background batch of up to 32 names while the read continues. A blocked batch prevents another CW batch from starting. Voice indexing continues independently during that wait.

Only the complete listing advances the scan timestamp and consumes retries. It includes names that did not fit in the queue. The next scan overlaps the start of the read to catch clips published during the delay. The metric `sdr_indexer_cw_listing_started_timestamp_seconds` shows the start time of an outstanding read and returns to zero when it finishes.

Each cycle also checks the text files of up to 64 recent pending voice recordings from the last two hours. This catches retries when the share still reports an old WAV modification time. The regular sweep continues to handle older recordings.

## Amateur voice and public weather audio

A receiver can load a `scan-plan.json` beside `unified_sdr.py` at process start. Each key is a capture ID. The selected fields override the corresponding environment settings. Use integer Hz for centers and ranges, and seconds for dwell overrides. Check the local queue, restart the receiver container in the same pod, then verify its startup settings and fresh recordings before moving to the next receiver.

Use `PRIORITY_FM_HZ` to reserve dynamic FM slots for open amateur repeaters and calling channels. The receiver tunes each listed channel inside the current usable span after settling. RF squelch still applies. Priority channels survive idle slot recycling and release on retune. Keep slots available for unexpected signals, and leave at least 10 kHz between the local oscillator and each monitored FM channel. The primary tuning center can be set with `DWELL_CENTER_HZ`.

Set `DWELL_SEC` for the initial primary visit. Repeating a center in `SCAN_CENTERS` schedules another visit using `SCAN_DURATIONS_SEC` or `SCAN_SEC`. Subtract the settling time from each visit when budgeting listening time. More frequent visits can cut short a transmission at a retune.

For a measured stationary interferer on a priority voice channel, `FM_NOTCH_OFFSETS_HZ` maps the channel in integer Hz (as a JSON key) to up to four signed offsets in Hz. Offsets must be 4–9.5 kHz from the center and at least 1 kHz apart. Each filter also removes wanted energy near that offset. Recheck the local spectrum before copying settings between receivers. Remove the entry if the interference moves.

With the noise guard and voice filter enabled, sustained hiss on a dynamic amateur FM slot leads to retries after 15, 60, 180 and then 300 seconds, capped by `NOISE_GUARD_COOLDOWN_SEC`. A peak rising 6 dB above both the detection threshold and the previous local peak can reopen discovery sooner. History expires after fifteen minutes without another rejection. Priority channels, APRS and SSTV bypass this delay. Weak or brief signals can still be missed.

Set `VOICE_FILTER` to `true` for a 3.6 kHz FM voice low-pass and rejection of clips with almost no speech-band energy. The recorder measures modulation before filtering. Weather, APRS and the two FM SSTV windows bypass this option. The filter can miss weak signals.

`SSB_DIALS` maps each selected center in Hz to one amateur voice dial and sideband. For example, `"SSB_DIALS": {"7650000": [7268000, "LSB"], "14600000": [14325000, "USB"]}` monitors the [Hurricane Watch Net](https://www.hwn.org/) frequencies during those two visits. The receiver isolates 300–3000 Hz on the selected side of the dial, estimates noise from nearby FFT bins and records 8 kHz mono audio to the voice inbox. The capture metadata carries the modulation. A net may be inactive, outside propagation range or transmitting during a different dwell. A receiver sweep cannot provide continuous emergency coverage.

Run `python3 tests/sideband_smoke.py unified_sdr.py` from the unified-sdr directory in the GNU Radio image to check both sidebands against synthetic audio, opposite-sideband interference and noise. No receiver is opened.

With `SSB_SEARCH` enabled, a second channel looks for rising energy across multiple speech frequencies between consecutive settled FFT measurements. The first measurement after a retune establishes a reference. Scheduled dials remain independent of this search.

For enabled 10 m and 6 m FM calling channels, the recorder centers peaks within 5 kHz of 29.600 or 52.525 MHz. Weaker peaks in the same FFT frame within the 10 kHz filter passband share that slot. Detections keep the original peak frequencies. The peak and channel center must fall in the same enabled FM range.

This example assumes a 2.4 MS/s tuner capable of receiving both centers. Use a primary center and fixed monitor appropriate for your local amateur band.

```json
{
  "example": {
    "SCAN_CENTERS": [162707500, 1293927500],
    "SCAN_DURATIONS_SEC": {"162707500": 30},
    "FM_RECORD_BANDS_HZ": "162400000,162425000,162450000,162475000,162500000,162525000,162550000,433000000-450000000,1293000000-1295000000",
    "FFT_INTERVAL": 0.25,
    "SLOT_RECYCLE_SEC": 8,
    "AUTO_SQUELCH_MARGIN_DB": 6
  }
}
```

During a weather visit the receiver selects the strongest enabled NOAA channel above the noise threshold. On the seven exact channels from 162.400 to 162.550 MHz, RF-gated clips that meet the duration checks bypass the voice noise filter. This preserves possible SAME headers and may also retain hiss. The voice worker transcribes the WAV. The EAS worker checks the same audio for SAME headers. Run the EAS script repeatedly. It returns a nonzero status on decoder errors and leaves the clip available for another attempt. A successful scan without a header marks the WAV with a sibling `.eas.checked` file until normal removal. Routine weather clips follow voice retention. Verified headers are separate text records with their own retention. Test messages are labeled separately.

Find NOAA broadcasts and their transcripts under **Weather → NOAA Weather Radio** (`/weather/radio`). The general feeds, recording browser, text search and autoplay exclude voice recordings within 3 kHz of the seven channels. The archive uses `/api/v1/files/browse?weather_only=true`. A scanner can opt into all live events with `/api/v1/events/stream?include_weather=true`. Direct recording links still work.

The Weather page separates radio history from online NWS alerts. A receiver can miss alerts during retunes, between visits or in poor reception. Use official warning services for safety.
