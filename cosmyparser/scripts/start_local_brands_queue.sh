#!/bin/zsh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
mkdir -p databases/parser/jobs
export PARSER_CATALOG_SQLITE_ONLY=1
export PYTHONUNBUFFERED=1
# Порожній local URL → scrape в цьому процесі (оновлений cosmy_parse), не на :8091.
export PARSER_LOCAL_URL=
LOG="$ROOT/databases/parser/jobs/local_brands_queue.log"
PIDFILE="$ROOT/databases/parser/jobs/local_brands_queue.pid"
: > "$LOG"
# Double-fork через python, щоб Cursor shell не вбивав чергу при виході.
ROOT="$ROOT" "$ROOT/.venv/bin/python" - <<'PY'
import os, sys, time
from pathlib import Path
root = Path(os.environ["ROOT"]).resolve()
log = root / "databases/parser/jobs/local_brands_queue.log"
pidfile = root / "databases/parser/jobs/local_brands_queue.pid"
script = root / "cosmyparser/scripts/run_local_brands_queue.py"
py = root / ".venv/bin/python"
if os.fork() > 0:
    time.sleep(0.5)
    print(f"started pid={pidfile.read_text().strip()} log={log}")
    raise SystemExit(0)
os.setsid()
if os.fork() > 0:
    raise SystemExit(0)
os.chdir(root)
os.environ["PARSER_CATALOG_SQLITE_ONLY"] = "1"
os.environ["PYTHONUNBUFFERED"] = "1"
os.environ["PARSER_LOCAL_URL"] = ""
sys.stdout.flush(); sys.stderr.flush()
with open(log, "a", encoding="utf-8") as fh:
    os.dup2(fh.fileno(), 1)
    os.dup2(fh.fileno(), 2)
os.closerange(3, 32)
pidfile.write_text(str(os.getpid()), encoding="utf-8")
os.execv(str(py), [str(py), "-u", str(script)])
PY
