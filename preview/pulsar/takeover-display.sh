#!/usr/bin/env bash
# Virtual display plus a loopback-only noVNC viewer for human takeover.
# View it from your own machine with: ssh -L 6080:127.0.0.1:6080 pulsar
# then open http://127.0.0.1:6080/vnc.html
set -euo pipefail

DISPLAY_NUM="${PIP_DISPLAY:-:99}"
VNC_PORT="${PIP_VNC_PORT:-5900}"
WEB_PORT="${PIP_NOVNC_PORT:-6080}"

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

Xvfb "$DISPLAY_NUM" -screen 0 1280x800x24 -nolisten tcp &
pids+=($!)
sleep 1
x11vnc -display "$DISPLAY_NUM" -localhost -rfbport "$VNC_PORT" -forever -shared -nopw -quiet &
pids+=($!)
websockify --web /usr/share/novnc 127.0.0.1:"$WEB_PORT" 127.0.0.1:"$VNC_PORT" &
pids+=($!)

echo "Display $DISPLAY_NUM ready. Viewer bound to 127.0.0.1:$WEB_PORT only."
wait
