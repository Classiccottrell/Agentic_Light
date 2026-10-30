#!/bin/bash
# spinup.sh — launch a long Claude task unattended inside a detached tmux session.
# bash 3.2 compatible. Logs go under System_Config/logs (gitignored *.log).

set -euo pipefail

WORKSPACE="$(cd "$(dirname "$0")/.." && pwd -P)"
SELF="$WORKSPACE/System_Config/$(basename "$0")"
LOGDIR="$WORKSPACE/System_Config/logs"

usage() {
  cat <<'USAGE'
Usage:
  spinup.sh <session-name> "<prompt>" [--dir <path>]   start a detached run
  spinup.sh ls                                         list claude-* sessions
  spinup.sh peek <name>                                last 200 lines (log tail if ended)
  spinup.sh attach <name>                              attach (detach with Ctrl-b d)
  spinup.sh stop <name>                                kill the session

Starts tmux session "claude-<name>" in --dir (default: repo root), running
  caffeinate -ims python3 System_Config/run_agent.py "<prompt>"
with output tee'd to System_Config/logs/spinup-<name>.log.

CAVEAT: tmux survives closing the terminal, NOT the Mac sleeping.
caffeinate -i/-m/-s keeps the Mac awake only while on power with the lid open,
or lid closed in clamshell mode (power + external display). For true
laptop-independent runs use a remote/cloud agent.
USAGE
}

die() { echo "spinup: $*" >&2; exit 1; }

valid_name() {
  case "$1" in
    ""|*[!A-Za-z0-9_-]*) die "session name must match [A-Za-z0-9_-]+ (got '$1')" ;;
  esac
}

need_tmux() { command -v tmux >/dev/null 2>&1 || die "tmux not found (brew install tmux)"; }
has_session() { tmux has-session -t "=claude-$1" 2>/dev/null; }

# Internal: runs inside tmux. Prompt is read from a file, never interpolated.
if [ "${1:-}" = "__run" ]; then
  name="$2"
  pf="$LOGDIR/spinup-$name.prompt"
  log="$LOGDIR/spinup-$name.log"
  prompt="$(cat "$pf")"
  rm -f "$pf"
  echo "[spinup] $(date '+%Y-%m-%d %H:%M:%S') start $name" | tee -a "$log"
  export BRAIN="$PWD"
  set +e
  caffeinate -ims python3 "$WORKSPACE/System_Config/run_agent.py" "$prompt" 2>&1 | tee -a "$log"
  rc="${PIPESTATUS[0]}"
  echo "[spinup] $(date '+%Y-%m-%d %H:%M:%S') exit $rc" | tee -a "$log"
  exit "$rc"
fi

cmd="${1:-}"
case "$cmd" in
  ""|-h|--help|help) usage; exit 0 ;;
  ls)
    need_tmux
    tmux ls 2>/dev/null | grep '^claude-' || echo "no claude-* sessions"
    exit 0 ;;
  peek)
    need_tmux; name="${2:-}"; valid_name "$name"
    if has_session "$name"; then
      tmux capture-pane -p -S -200 -t "=claude-$name:" | tail -n 200
    elif [ -f "$LOGDIR/spinup-$name.log" ]; then
      echo "[session ended - log tail]"; tail -n 200 "$LOGDIR/spinup-$name.log"
    else
      die "no session or log for '$name'"
    fi
    exit 0 ;;
  attach)
    need_tmux; name="${2:-}"; valid_name "$name"
    has_session "$name" || die "no session claude-$name"
    exec tmux attach -t "=claude-$name" ;;
  stop)
    need_tmux; name="${2:-}"; valid_name "$name"
    has_session "$name" || die "no session claude-$name"
    tmux kill-session -t "=claude-$name"
    rm -f "$LOGDIR/spinup-$name.prompt"
    echo "stopped claude-$name"
    exit 0 ;;
esac

# start: <name> "<prompt>" [--dir <path>]
name="$1"; prompt="${2:-}"
[ -n "$prompt" ] || { usage >&2; exit 1; }
shift 2
dir="$WORKSPACE"
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir needs a path"; dir="$2"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done
valid_name "$name"
need_tmux
command -v python3 >/dev/null 2>&1 || die "python3 not found on PATH"
command -v caffeinate >/dev/null 2>&1 || die "caffeinate not found"
[ -d "$dir" ] || die "--dir not a directory: $dir"
dir="$(cd "$dir" && pwd -P)"
has_session "$name" && die "session claude-$name already exists"

mkdir -p "$LOGDIR"
pf="$LOGDIR/spinup-$name.prompt"
( umask 077; printf '%s' "$prompt" > "$pf" )

# Only validated name + script path go into the tmux command; prompt travels via file.
tmux new-session -d -s "claude-$name" -c "$dir" "$(printf '%q %q __run %q' /bin/bash "$SELF" "$name")"
echo "started claude-$name in $dir"
echo "log: $LOGDIR/spinup-$name.log"
echo "peek: $SELF peek $name"
