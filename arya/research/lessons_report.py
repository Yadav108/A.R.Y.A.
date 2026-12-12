"""
How well does ARYA learn from its mistakes? (arya/memory/lessons.py)

    python -m arya.research.lessons_report              # the turn journal: failure and repeat-mistake rates
    python -m arya.research.lessons_report --history    # baseline from your chat history (before lessons existed),
                                                        # and the meaning lessons ARYA would have learned from it

The north-star number is the repeat-mistake rate: of the turns that needed fixing, how many repeated an earlier
failure (MiniLM similarity >= 0.90 to an earlier failed request). Lessons exist to push it towards zero.
Nothing here writes anything; the history is opened read only.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime


def _journal(days: float) -> int:
    from arya.memory import lessons

    s = lessons.stats(days)
    print(f"Turn journal, last {days:g} days ({lessons._db_path()})")
    if not s["turns"]:
        print("  no graded turns yet")
        return 0
    print(f"  turns graded:       {s['turns']}")
    print(f"  needed fixing:      {s['failures']} ({100 * s['failure_rate']:.1f} %)")
    print(f"  repeat mistakes:    {s['repeats']} ({100 * s['repeat_rate']:.1f} % of failures)")
    print(f"  lessons:            {s['active']} active, {s['candidates']} candidates, {s['retired']} retired")
    print(f"  lessons applied:    {s['applied']} (worked {s['worked']}, misfired {s['misfired']})")
    print("  by route (turns / needed fixing):")
    for route, n, f in s["by_route"][:15]:
        print(f"    {route:28} {n:5} {f:5}  {100 * f / n:5.1f} %")
    return 0


def _history(db_path: str | None) -> int:
    """Grade every turn in the old chat history with the same rules, as a baseline (routes are unknown there)."""
    from arya.memory import database, lessons

    path = db_path or str(database.DB_PATH)
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = c.execute("SELECT id, role, content, timestamp FROM messages ORDER BY id").fetchall()
    turns, prev, reply = [], None, ""
    for r in rows:
        if r["role"] == "assistant":
            reply = r["content"]
            if prev is not None:
                prev["asked"] = int(reply.rstrip().endswith("?"))
            continue
        try:
            at = datetime.fromisoformat(str(r["timestamp"])).timestamp()
        except ValueError:
            at = time.time()
        cur = {"at": at, "said": r["content"], "understood": r["content"], "asked": 0, "outcome": None}
        if prev is not None:
            prev["outcome"], _ = lessons.outcome(prev, r["content"], at)
            meant = lessons.meaning_from_correction(prev["said"], r["content"]) \
                if at - prev["at"] <= lessons.RECENT_S else None
            if meant:
                print(f"  would have learned: {meant[0]} = {meant[1]}   (after {prev['said'][:50]!r})")
        turns.append(cur)
        prev = cur
    graded = [t for t in turns if t["outcome"] not in (None, "none", "not_for_me")]
    failed = [t for t in graded if t["outcome"] in lessons.FAILED]
    seen, repeats = [], 0
    for t in failed:
        v = lessons._vec(t["said"])
        repeats += any(float(v @ w) >= lessons.APPLY_AT for w in seen)
        seen.append(v)
    kinds = {k: sum(t["outcome"] == k for t in failed) for k in sorted(lessons.FAILED)}
    print(f"History baseline ({path}, read only)")
    print(f"  user turns graded:  {len(graded)}")
    print(f"  needed fixing:      {len(failed)} ({100 * len(failed) / max(1, len(graded)):.1f} %)  {kinds}")
    print(f"  repeat mistakes:    {repeats} ({100 * repeats / max(1, len(failed)):.1f} % of failures)")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--days", type=float, default=30.0)
    ap.add_argument("--history", action="store_true", help="baseline from the chat history (arya.db)")
    ap.add_argument("--db", help="another arya.db for --history")
    args = ap.parse_args()
    return _history(args.db) if args.history else _journal(args.days)


if __name__ == "__main__":
    sys.exit(main())
