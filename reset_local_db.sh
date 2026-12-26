#!/usr/bin/env bash
# Start a fresh day for local testing: no mission chosen, nothing done yet today, 1000 coins.
# Words, word progress and the aquarium stay as they are.
#
#   ./reset_local_db.sh            # the original student (from [auth] in settings.toml)
#   ./reset_local_db.sh sam        # another student
#
# Opens data/db.json on this Mac directly, so it can't reach the live (Firestore) database,
# whatever SPELLING_STORE is set to.
set -euo pipefail
cd "$(dirname "$0")"

.venv/bin/python - "${1:-}" <<'PY'
import sys
from datetime import timedelta

from app import config, economy, missions
from app.scheduler import today
from app.store import MIGRATE, LocalStore

COINS = 1000

if not (config.DATA_DIR / "db.json").exists():
    sys.exit(f"No local data yet: {config.DATA_DIR / 'db.json'}")
base = LocalStore(config.DATA_DIR)
if base.needs_migration():
    sys.exit(MIGRATE)
store = base.for_student(sys.argv[1] or config.default_student())
day = today().isoformat()
db = store.dump()
docs, logs = db.setdefault("docs", {}), db.setdefault("logs", {})

docs.get(missions.MISSIONS, {}).pop(day, None)
docs["saved_progress"] = {}                            # games left part-way through
for log in (economy.LEDGER, "responses"):              # today's coins and writing
    logs[log] = [r for r in logs.get(log, []) if r["date"] != day]
meta = db.get("meta") or {}
if meta.get("last_practice_date") == day:              # spelling counts the next session as a new day
    meta["last_practice_date"] = (today() - timedelta(days=1)).isoformat()
store.load_dump(db)

if change := COINS - economy.balance(store):
    economy.award(store, "test_reset", change, "reset_local_db.sh")
print(f"Fresh day: no mission chosen, {economy.balance(store)} coins. Reload any open pages.")
print(f"Changed only {store.where()}")
PY
