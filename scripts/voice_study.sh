#!/usr/bin/env bash
# Record one voice-call study against a fresh app, and transcribe it.
#
# Usage: scripts/voice_study.sh [--stall SECONDS] NAME "first thing to say" "second thing" ...
#   --stall: stop when nothing on screen changes for this long (default 60). Any change
#   resets it.
#   An utterance that starts with "!" interrupts Roylance (see record_voice_call.py).
#
# Each run gets its own folder, .podman/studies/NAME-<time>/, with:
#   voice_call.mp4  the video with sound      call.json     turns, clips, the browser's call log
#   timeline.csv    one line per second       voice-logs/   the server's full call record
#   study.db        the chat, tool calls      server.log    record.log
#
# Models come from .env and the config defaults. Web Fetch is on.
# The recorder stops a call that ends early, stalls, or runs over 2 minutes a turn (exit 3).
# It still writes what it recorded.
# Env: STUDY_TIMEOUT, a last-resort kill in seconds. It loses the outputs.
set -euo pipefail

STALL=60
if [ "${1:-}" = "--stall" ]; then
  STALL=$2
  shift 2
fi
if [ $# -lt 2 ]; then
  sed -n 2,16p "$0"
  exit 2
fi
NAME=$1
shift

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"
OUT=".podman/studies/$NAME-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"

# Chromium refuses some ports (10080 is one). None are in 10100-10199.
PORT=$(python3 -c '
import socket
for port in range(10100, 10200):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            continue
        print(port)
        break
')

# uvicorn reads .env below. It does not override these.
export CONVERSATIONS_DB_PATH="$OUT/study.db"
export VOICE_LOG_DIR="$OUT/voice-logs"
# A check-in that comes due ends the call (lunch, evening and late).
export ALLY_CHECKINS=off

uv run uvicorn app.main:app --port "$PORT" --env-file .env >"$OUT/server.log" 2>&1 &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null || true' EXIT

for _ in $(seq 60); do
  if curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then break; fi
  if ! kill -0 "$SERVER" 2>/dev/null; then
    echo "The server did not start. See $OUT/server.log" >&2
    exit 1
  fi
  sleep 0.5
done
echo "server: http://127.0.0.1:$PORT, output: $OUT"

# The image store is large. scripts/podman-big.sh keeps it on the /workspace disk.
export PODMAN="${PODMAN:-$REPO/scripts/podman-big.sh}"
status=0
DEADLINE=$((120 * $# + 60))
# --foreground: Ctrl-C reaches the recorder. The extra 10 minutes cover setup and encoding.
timeout --foreground "${STUDY_TIMEOUT:-$((DEADLINE + 600))}" scripts/in-browser-container.sh \
  --with piper-tts --with faster-whisper --with imageio-ffmpeg --with numpy \
  python scripts/record_voice_call.py --url "http://127.0.0.1:$PORT" --out "$OUT" --web-fetch \
  --stall "$STALL" --deadline "$DEADLINE" "$@" >"$OUT/record.log" 2>&1 || status=$?
if [ "$status" -eq 3 ]; then
  # Stopped early. The video and call.json so far are written.
  grep -h "STOPPED" "$OUT/record.log" >&2 || true
elif [ "$status" -ne 0 ]; then
  echo "The recorder exited with $status. See $OUT/record.log" >&2
  exit "$status"
fi

# --no-project: with --python alone, uv rebuilds the project venv.
uv run --no-project --python 3.13 --with faster-whisper \
  python scripts/wav_timeline.py "$OUT/audio.wav" >"$OUT/timeline.csv" 2>"$OUT/timeline.log"

grep -h "voice call .* started" "$OUT/server.log" | sed 's/^.*voice call/voice call/' || true
ls -1 "$OUT"
exit "$status"
