#!/data/data/com.termux/files/usr/bin/bash
# J2 Cloud - Startup script for Termux
# Usage:
#   ./start_j2cloud.sh          # Start server only (localhost:8080)
#   ./start_j2cloud.sh --tunnel # Start server + serveo.net public tunnel

cd "$(dirname "$0")" || exit 1

SERVER_SCRIPT="./server/app.py"
TUNNEL_SCRIPT="./serveo_tunnel.py"
TUNNEL_PID_FILE=".serveo.pid"
TUNNEL_URL_FILE=".serveo_url.txt"

# ── Kill stale processes from previous runs ─────────────────────────────

# Kill old server if running
stale=$(ps aux | grep "[p]ython3.*app\.py" | awk '{print $2}')
if [ -n "$stale" ]; then
    echo "Killing stale J2Cloud server(s): $stale"
    echo "$stale" | xargs kill 2>/dev/null || true
    sleep 1
fi

# Kill any leftover tunnel processes
stale_tunnels=$(ps aux | grep "[s]erveo_tunnel" | awk '{print $2}')
[ -n "$stale_tunnels" ] && echo "$stale_tunnels" | xargs kill 2>/dev/null || true
stale_ssh=$(ps aux | grep "[s]sh.*serveo\.net" | awk '{print $2}')
[ -n "$stale_ssh" ] && echo "$stale_ssh" | xargs kill -9 2>/dev/null || true
sleep 1
rm -f "$TUNNEL_PID_FILE" "$TUNNEL_URL_FILE"

# ── Start server ──────────────────────────────────────────────────────

echo "Starting J2 Cloud server..."
python3 "$SERVER_SCRIPT" &
SERVER_PID=$!
echo "Server PID: $SERVER_PID (port 8080)"

# ── Start tunnel if requested ─────────────────────────────────────────

if [ "${1:-}" = "--tunnel" ]; then
    echo ""
    echo "Starting serveo.net tunnel (requires stable internet connection)..."

    # Kill any previous tunnel
    if [ -f "$TUNNEL_PID_FILE" ]; then
        old_pid=$(cat "$TUNNEL_PID_FILE" 2>/dev/null)
        kill "$old_pid" 2>/dev/null || true
        rm -f "$TUNNEL_PID_FILE"
    fi

    python3 "$TUNNEL_SCRIPT" start > "$TUNNEL_URL_FILE" 2>&1 &
    TUNNEL_PID=$!
    echo "$TUNNEL_PID" > "$TUNNEL_PID_FILE"
    echo "Tunnel PID: $TUNNEL_PID"
fi

echo ""
echo "Press Ctrl+C to stop all services."

# ── Cleanup on exit ───────────────────────────────────────────────────

cleanup() {
    echo ""
    echo "Shutting down..."
    kill "$SERVER_PID" 2>/dev/null
    if [ -f "$TUNNEL_PID_FILE" ]; then
        tp=$(cat "$TUNNEL_PID_FILE" 2>/dev/null)
        kill "$tp" 2>/dev/null
        rm -f "$TUNNEL_PID_FILE" "$TUNNEL_URL_FILE"
    fi
    exit 0
}

trap cleanup SIGINT SIGTERM

# ── Wait for everything ───────────────────────────────────────────────

wait "$SERVER_PID" 2>/dev/null || true
echo "J2 Cloud stopped."
