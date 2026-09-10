#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  Stop and restart the whole project: FastAPI backend + Vite frontend.
#  macOS and Linux. The Windows equivalent is restart.bat.
#
#    ./restart.sh          stop both, start both, open the browser
#    ./restart.sh stop     stop both and exit
#    ./restart.sh reload   same as start, but the API restarts on a code edit
#    ./restart.sh api      API only, no frontend, no browser
#
#  If the exec bit did not survive the clone: `bash restart.sh` works too, or
#  `chmod +x restart.sh` once.
#
#  Unlike the Windows script there are no separate terminal windows: each server
#  runs detached with its output in ./logs, which is the same behaviour whether
#  this is run from a desktop Terminal or over SSH. The last lines are printed
#  on failure and the tail commands are printed on success.
#
#  The browser is opened only after both servers answer, so the first paint is a
#  working screen rather than a connection error to reload past.
# ---------------------------------------------------------------------------
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Two subprojects, calling-panel style: the API and the SPA each live in their
# own folder beside this script. The API must also RUN from its folder --
# app/config.py reads `.env` and writes `./costs.md` relative to the working
# directory, so starting it from here would boot on defaults and no secrets.
API_DIR="$ROOT/fastapi-image-analysis"
# Keep the previous Vite app beside the migrated console as a rollback path.
WEB_DIR="$ROOT/react-image-analysis-next"
LOG_DIR="$ROOT/logs"
API_PORT=8000
# Pinned in react-image-analysis-next/vite.config.ts with strictPort, so this is the port Vite
# uses or it refuses to start. It cannot drift to 5174 behind our back.
WEB_PORT=5173
API_URL="http://127.0.0.1:$API_PORT"
# localhost, not 127.0.0.1: Vite binds whatever `localhost` resolves to, which
# on some machines is ::1 only. Polling the IPv4 literal would time out against
# a dev server that had been up for a minute.
WEB_URL="http://localhost:$WEB_PORT"

MODE="${1:-start}"
case "$MODE" in
  start|stop|reload|api) ;;
  *) echo "Unknown option \"$MODE\". Use: start | stop | reload | api" >&2; exit 2 ;;
esac

mkdir -p "$LOG_DIR"

# --- finding an interpreter -------------------------------------------------
# Resolved lazily, because `stop` needs no interpreter at all -- refusing to
# shut a server down over a missing venv would be the wrong way round.
#
# Scripts/ is checked as well as bin/ so this script also works under Git Bash
# or WSL against a venv that was created by Windows.
resolve_python() {
  for candidate in \
    "$API_DIR/venv/bin/python" "$API_DIR/.venv/bin/python" \
    "$API_DIR/venv/Scripts/python.exe" "$API_DIR/.venv/Scripts/python.exe"
  do
    if [ -x "$candidate" ]; then
      PY="$candidate"
      break
    fi
  done

  if [ -z "${PY:-}" ]; then
    if command -v python3 >/dev/null 2>&1; then
      PY="$(command -v python3)"
      echo "NOTE: no venv in fastapi-image-analysis/, using $PY"
      echo "      cd fastapi-image-analysis && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
    else
      echo "ERROR: no python found. Install Python 3, then:" >&2
      echo "       cd fastapi-image-analysis && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
      exit 1
    fi
  fi

  if ! "$PY" -c "import uvicorn" >/dev/null 2>&1; then
    echo "ERROR: uvicorn is not installed for $PY" >&2
    echo "       $PY -m pip install -r requirements.txt" >&2
    exit 1
  fi
}

# --- helpers ----------------------------------------------------------------

# Can we see who owns a port at all? lsof ships with macOS; on a slim Linux
# image neither it nor ss may be there. Without one of them an occupied port
# looks free, and "nothing on port 8000" while a server is running is a worse
# outcome than saying so -- hence the warning rather than a silent empty list.
HAVE_PORT_TOOL=1
if ! command -v lsof >/dev/null 2>&1 && ! command -v ss >/dev/null 2>&1; then
  HAVE_PORT_TOOL=0
fi

# Every pid listening on a port.
pids_on_port() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -ti "tcp:$port" -sTCP:LISTEN 2>/dev/null || true
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnpH "sport = :$port" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u || true
  fi
}

# taskkill /T has no direct POSIX twin: `kill PID` reaches only the parent, and
# `npm run dev` exiting while its node child keeps port 5173 is exactly the case
# that blocks the next start. Each server is launched under setsid where it
# exists, so its pid leads a process group of its own and the negative pid
# reaches the whole tree. OUR_PGID guards the degenerate case -- no setsid, so
# the server sits in this script's own group, where -PGID would kill the script
# mid-stop -- by falling back to signalling the single process.
OUR_PGID="$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')"

signal_tree() {
  local pid="$1" sig="$2" pgid
  pgid="$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')"
  if [ -n "$pgid" ] && [ "$pgid" = "$pid" ] && [ "$pgid" != "${OUR_PGID:-}" ]; then
    kill "-$sig" "-$pgid" 2>/dev/null && return 0
  fi
  kill "-$sig" "$pid" 2>/dev/null || true
}

stop_port() {
  local port="$1" name="$2" pids
  if [ "$HAVE_PORT_TOOL" = 0 ]; then
    echo "  $name: cannot check port $port (no lsof or ss) — relying on logs/*.pid and the command-line sweep"
    return 0
  fi
  pids="$(pids_on_port "$port")"
  if [ -z "$pids" ]; then
    echo "  $name: nothing on port $port"
    return 0
  fi
  for pid in $pids; do
    echo "  $name: stopping pid $pid on port $port"
    # SIGTERM first: uvicorn closes its socket and Vite cleans up its cache,
    # and a process killed with -9 can leave the port in TIME_WAIT.
    signal_tree "$pid" TERM
  done
  for _ in $(seq 1 20); do
    [ -z "$(pids_on_port "$port")" ] && return 0
    sleep 0.25
  done
  for pid in $(pids_on_port "$port"); do
    echo "  $name: pid $pid ignored SIGTERM, forcing"
    signal_tree "$pid" KILL
  done
  for _ in $(seq 1 20); do
    [ -z "$(pids_on_port "$port")" ] && return 0
    sleep 0.25
  done
  echo "  WARNING: port $port is still bound"
}

# --- kill leftovers the port scan missed (dead parent, live child) ----------
# The counterpart to the .bat's command-line sweep, and the only check that
# works at all on a box with neither lsof nor ss.
#
# Matching on the command line alone is not safe -- an editor or a grep carrying
# the pattern in its own arguments would match too -- so a match has to name
# something only the real server has. $2 is that second condition, and it is
# compared literally with `grep -F`: the checkout can sit under a directory with
# spaces, dots or brackets in its name, none of which survive being pasted into
# a regex. `pgrep -f node` alone would hit every node on the box, including a
# sibling checkout's dev server; the same call plus this checkout's own
# node_modules hits only ours. pgrep never matches itself, and $$ is skipped so
# the sweep cannot kill the script that is running it.
stop_matching() {
  local pattern="$1" must="$2" name="$3" pid cmd hits=""
  command -v pgrep >/dev/null 2>&1 || return 0
  for pid in $(pgrep -f "$pattern" 2>/dev/null || true); do
    [ "$pid" = "$$" ] && continue
    if [ -n "$must" ]; then
      cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
      printf '%s' "$cmd" | grep -qF -- "$must" || continue
    fi
    hits="$hits $pid"
  done
  [ -n "$hits" ] || return 0
  for pid in $hits; do
    echo "  $name: stopping pid $pid"
    signal_tree "$pid" TERM
  done
  sleep 0.5
  for pid in $hits; do
    kill -0 "$pid" 2>/dev/null || continue
    echo "  $name: pid $pid ignored SIGTERM, forcing"
    signal_tree "$pid" KILL
  done
}

# The pid this script recorded when it started the server. Covers the process
# that outlived its port binding, and is the only handle available at all when
# there is no lsof or ss.
#
# The file is removed only once the process is actually gone: deleting it first
# and then failing to kill anything would throw away the one record of what to
# stop, leaving a server this script can no longer shut down.
stop_pidfile() {
  local file="$1" name="$2" want="$3" pid cmd
  [ -f "$file" ] || return 0
  pid="$(cat "$file" 2>/dev/null || true)"
  if [ -z "${pid:-}" ]; then
    rm -f "$file"
    return 0
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$file"   # already dead, nothing to keep the record for
    return 0
  fi

  # Guard against pid reuse -- but only when ps can actually tell us. When it
  # returns nothing we trust the file, because we wrote it ourselves and the
  # alternative is refusing to stop a server that is demonstrably alive.
  cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  if [ -n "$cmd" ] && ! printf '%s' "$cmd" | grep -Eq "$want"; then
    echo "  $name: pid $pid is now something else, leaving it alone"
    rm -f "$file"
    return 0
  fi

  echo "  $name: stopping pid $pid"
  signal_tree "$pid" TERM
  for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || { rm -f "$file"; return 0; }
    sleep 0.25
  done
  echo "  $name: pid $pid ignored SIGTERM, forcing"
  signal_tree "$pid" KILL
  for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || { rm -f "$file"; return 0; }
    sleep 0.25
  done
  echo "  WARNING: $name pid $pid is still alive — kill it by hand"
}

wait_for() {
  local url="$1" name="$2"
  for _ in $(seq 1 120); do
    if curl -fsS -o /dev/null "$url" 2>/dev/null; then
      echo "  $name is up"
      return 0
    fi
    sleep 0.5
  done
  echo "  WARNING: $name did not answer at $url after 60s"
  return 1
}

open_url() {
  if command -v open >/dev/null 2>&1; then
    open "$1"                       # macOS
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$1" >/dev/null 2>&1 & # Linux desktop
  else
    echo "  (no opener found — visit $1)"
  fi
}

tail_log() {
  echo "  --- last 15 lines of ${1#$ROOT/} ---"
  tail -n 15 "$1" 2>/dev/null | sed 's/^/  /'
}

WANT_WEB=1
[ "$MODE" = "api" ] && WANT_WEB=0

# --- stop -------------------------------------------------------------------
echo
echo "=== Stopping ==="
# Recorded pid, then port, then command line. The pid is the parent -- uvicorn,
# or the npm that runs Vite -- and signalling its group shuts its children down
# with it. The port sweep catches whatever survived that, which is the case the
# pid alone cannot cover: npm exiting while its node child keeps the socket. The
# command-line sweep catches the last one neither covers, and is the only check
# that works at all on a box with no lsof and no ss: a child that outlived its
# parent without ever holding the socket.
stop_pidfile "$LOG_DIR/api.pid" "API" "uvicorn"
stop_port "$API_PORT" "API"
stop_matching "uvicorn app\.main:app" "" "API (orphan)"
# `npm run dev`, so the recorded command says npm; vite covers a node child if
# the pid file was ever written by a different launcher.
stop_pidfile "$LOG_DIR/web.pid" "Web" "npm|vite|node"
stop_port "$WEB_PORT" "Web"
stop_matching "node" "$WEB_DIR/node_modules" "Web (orphan)"

if [ "$MODE" = "stop" ]; then
  echo
  echo "Both stopped."
  exit 0
fi

resolve_python

# --- the frontend needs its packages before it can be started ---------------
if [ "$WANT_WEB" = 1 ] && [ ! -d "$WEB_DIR/node_modules" ]; then
  echo
  echo "=== Installing frontend packages ==="
  if ! command -v npm >/dev/null 2>&1; then
    echo "  ERROR: npm not found. Install Node, or run: ./restart.sh api" >&2
    exit 1
  fi
  echo "  node_modules is missing, running npm install in ./frontend"
  ( cd "$WEB_DIR" && npm install ) || { echo "  ERROR: npm install failed" >&2; exit 1; }
fi

RELOAD=()
[ "$MODE" = "reload" ] && RELOAD=(--reload)

# --- start ------------------------------------------------------------------
# setsid gives each server a process group of its own, which is what lets the
# stop above signal a whole tree. A background job in a non-interactive shell is
# never already a group leader, so setsid execs in place instead of forking and
# $! stays the server's own pid. Stock macOS has no setsid: there the launch is
# plain nohup, and the port and command-line sweeps do the cleanup instead.
SETSID=""
command -v setsid >/dev/null 2>&1 && SETSID="setsid"

echo
echo "=== Starting ==="
echo "  API   -> $API_URL"
echo "  Docs  -> $API_URL/docs"
( cd "$API_DIR" && nohup $SETSID "$PY" -m uvicorn app.main:app \
    --host 127.0.0.1 --port "$API_PORT" "${RELOAD[@]}" \
    > "$LOG_DIR/api.log" 2>&1 & echo $! > "$LOG_DIR/api.pid" )

if [ "$WANT_WEB" = 1 ]; then
  echo "  Web   -> $WEB_URL"
  ( cd "$WEB_DIR" && nohup $SETSID npm run dev \
      > "$LOG_DIR/web.log" 2>&1 & echo $! > "$LOG_DIR/web.pid" )
fi

# --- wait -------------------------------------------------------------------
echo
echo "=== Waiting ==="
API_UP=0
wait_for "$API_URL/health" "API" || API_UP=1
[ "$API_UP" = 0 ] || tail_log "$LOG_DIR/api.log"

WEB_UP=0
if [ "$WANT_WEB" = 1 ]; then
  wait_for "$WEB_URL/" "Web" || WEB_UP=1
  [ "$WEB_UP" = 0 ] || tail_log "$LOG_DIR/web.log"
fi

# --- open, but only at something that answered ------------------------------
echo
if [ "$WANT_WEB" = 1 ]; then
  if [ "$WEB_UP" = 0 ]; then
    echo "=== Opening ==="
    echo "  $WEB_URL"
    open_url "$WEB_URL"
  else
    echo "  Not opening a browser: the frontend never answered."
  fi
elif [ "$API_UP" = 0 ]; then
  echo "=== Opening ==="
  echo "  $API_URL/docs"
  open_url "$API_URL/docs"
fi

echo
if [ "$WANT_WEB" = 1 ]; then
  echo "Frontend: $WEB_URL     API docs: $API_URL/docs"
  echo "Logs:     tail -f logs/api.log  ·  tail -f logs/web.log"
else
  echo "API docs: $API_URL/docs"
  echo "Logs:     tail -f logs/api.log"
fi
echo "Stop:     ./restart.sh stop"

# A server that never answered is a failed start, and the exit code has to say
# so -- this script gets called from other tooling.
[ "$API_UP" = 0 ] && [ "$WEB_UP" = 0 ] || exit 1
exit 0
