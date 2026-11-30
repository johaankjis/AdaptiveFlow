#!/bin/bash
# MapleLeaf M-Demo — one-command macOS launcher.
#
#   bash demo/run_mac.sh                         # replay demo/data/replay.json
#   bash demo/run_mac.sh ~/Downloads/m3.2-run-006.tar.gz ~/Downloads/m3.2-run-007.tar.gz \
#       ~/Downloads/mapleleaf-m33-figures.tar.gz ~/Downloads/mapleleaf-m4b-study.tar.gz
#                                                # import archives first, then replay
#
# Environment: MDEMO_BROWSER=chrome (default if installed) | safari
#              MDEMO_PORT=8000
# Uses only the macOS system python3 (3.9+) and the standard library.
set -euo pipefail

DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${MDEMO_PORT:-8000}"
URL="http://127.0.0.1:${PORT}/?record=1"   # title card first; Space starts the 80 s run

command -v python3 >/dev/null || { echo "python3 not found: run  xcode-select --install"; exit 1; }

if [ "$#" -gt 0 ]; then
  python3 "$DEMO_DIR/import_archive.py" "$@"
fi
if [ ! -f "$DEMO_DIR/data/replay.json" ]; then
  echo "demo/data/replay.json is missing: pass the artifact archive(s), e.g."
  echo "  bash demo/run_mac.sh ~/Downloads/m3.2-run-006.tar.gz ~/Downloads/m3.2-run-007.tar.gz \\"
  echo "       ~/Downloads/mapleleaf-m33-figures.tar.gz ~/Downloads/mapleleaf-m4b-study.tar.gz"
  exit 1
fi
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port $PORT is busy: MDEMO_PORT=8123 bash demo/run_mac.sh"
  exit 1
fi

python3 "$DEMO_DIR/serve.py" "$PORT" &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null || true' EXIT INT TERM
for _ in 1 2 3 4 5 6 7 8 9 10; do
  curl -fs "http://127.0.0.1:${PORT}/" >/dev/null 2>&1 && break
  sleep 0.3
done

BROWSER="${MDEMO_BROWSER:-}"
if [ -z "$BROWSER" ]; then
  if [ -d "/Applications/Google Chrome.app" ]; then BROWSER=chrome; else BROWSER=safari; fi
fi
case "$BROWSER" in
  chrome)
    # separate profile so the window opens fresh, full screen, without the tab strip
    open -na "Google Chrome" --args --user-data-dir="${TMPDIR:-/tmp}/mapleleaf-demo-chrome" \
      --no-first-run --start-fullscreen --app="$URL" ;;
  safari)
    open -a Safari "$URL"
    echo "Safari: press F (or View > Enter Full Screen) once the page shows." ;;
  *) open "$URL" ;;
esac

echo "Demo at $URL : start your screen recording, then press Space. H shows the controls. Ctrl+C here stops the server."
wait "$SERVER"
