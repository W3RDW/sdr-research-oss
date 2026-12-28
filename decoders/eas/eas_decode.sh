#!/bin/sh
# One pass over the seven public NOAA Weather Radio channels. Only confirmed
# SAME headers go into the event directory. Never publish a decoder failure.
set -eu
AUDIO_DIR=${AUDIO_DIR:-/data/audio/voice}
OUT_DIR=${OUT_DIR:-/data/text/eas}
MIN_FILE_AGE_SEC=${MIN_FILE_AGE_SEC:-15}
SCAN_WINDOW_SEC=${SCAN_WINDOW_SEC:-86400}
mkdir -p "$OUT_DIR"
test -r "$AUDIO_DIR" && test -d "$AUDIO_DIR" || exit 1
command -v sox >/dev/null
multimon-ng -h 2>&1 | grep -qw EAS || exit 1
now=$(date +%s)
raw=$(mktemp)
trap 'rm -f "$raw"' EXIT
errors=0
for f in "$AUDIO_DIR"/162*.wav; do
  base=${f##*/}
  base=${base%.wav}
  case "${base%_*}" in
    162400000|162425000|162450000|162475000|162500000|162525000|162550000) ;;
    *) continue ;;
  esac
  epoch=${base##*_}
  case "$epoch" in ''|*[!0-9]*) continue ;; esac
  [ "$epoch" -ge "$((now - SCAN_WINDOW_SEC))" ] || continue
  out="$OUT_DIR/$base.txt"
  checked="$AUDIO_DIR/$base.eas.checked"
  if [ -s "$out" ] || [ -f "$checked" ]; then continue; fi
  mtime=$(stat -c %Y "$f") || { errors=1; continue; }
  [ "$((now - mtime))" -ge "$MIN_FILE_AGE_SEC" ] || continue

  # multimon-ng can exit successfully even if its SoX subprocess failed.
  # Check conversion separately, using short-lived local mono PCM.
  if ! sox "$f" -t raw -e signed-integer -b 16 -c 1 -r 22050 "$raw" ||
     [ ! -s "$raw" ] || ! decoded=$(multimon-ng -q -t raw -a EAS "$raw"); then
    echo "EAS decode failed, will retry" >&2
    errors=1
    continue
  fi
  # Ignore partial headers, end-of-message tones and repeated copies.
  headers=$(printf '%s\n' "$decoded" | awk '/^EAS: ZCZC-/ && !seen[$0]++')
  if [ -n "$headers" ]; then
    printf '%s\n' "$headers" > "$out.tmp"
    mv "$out.tmp" "$out"
    echo "SAME header decoded"
  else
    touch "$checked"
    echo "Weather audio checked, no SAME header"
  fi
done
exit "$errors"
