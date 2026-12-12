"""
Lessons: ARYA learns from its own mistakes, not only facts about you.

Learned memories (arya/memory/learning.py) record what is true about *you*. This module records what ARYA got
*wrong* and how you fixed it, so the same mistake doesn't happen twice. That is the loop most assistants lack:
they remember your birthday but mishear "MCP" the same way every week.

    turn journal  ->  outcome of each turn  ->  lesson  ->  gate  ->  applied  ->  kept or retired
    (every turn)      (from your next move)     (fix)       (bench)    (next time)  (by its own record)

1. Turn journal. Every outer turn is one row: what you said, what ARYA understood, which part of ARYA answered,
   how long it took. Local only (%LOCALAPPDATA%\\ARYA\\lessons.db), like the rest of your history.

2. Outcome. Your next move grades the turn before it, with rules (no model call): "no, I meant …" = corrected;
   "it didn't work" = complained; the same request again in other words within a minute = rephrased; "that wasn't
   for you" = not for ARYA; anything else, or silence = fine. "No." to a question ARYA asked is an *answer*,
   never a correction.

3. Lessons, two kinds:
   * meaning: "MCP." -> wrong guess -> "No, I'm speaking of model context protocol." The acronym's letters match
     the words, so ARYA keeps "MCP = Model Context Protocol" and, whenever MCP comes up again, tells the model.
     "When I say NICOS I mean the neutron instrument control system" teaches it directly.
   * redo: a request that failed, followed by the request that worked ("put on something relaxing" went to the
     model; "play lofi beats on YouTube Music" then opened it). Next time the first one is heard (nearly the same
     words, the same numbers), ARYA runs the version that worked.

4. Gate. A redo lesson is never allowed to change a request your routing benchmark already pins down
   (arya/eval/routes.yaml + dialogues.yaml): if the lesson's trigger is that close to a benchmark sentence that
   must go elsewhere, it is rejected. Only actions that are safe to run again are learned (no deleting, moving,
   messaging, locking). One explicit complaint or correction is enough; a silent rephrase must happen twice.

5. Kept or retired. Every time a lesson is applied, your next move grades it. Two misfires, more than it has
   worked, and it retires itself. "What have you learned from your mistakes?", "forget lesson 2",
   "forget that lesson", "forget what MCP means", "how often do you repeat mistakes?".

The number that says whether this works is the repeat-mistake rate: how many failures look like an earlier
failure (python -m arya.research.lessons_report). A self-learning assistant should drive it towards zero.

ARYA_LESSONS=0 turns it all off (tests, benchmark runs).
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ENABLED = os.getenv("ARYA_LESSONS", "1") != "0"
DB_OVERRIDE: Path | None = None

RECENT_S = 120.0            # your next move grades a turn only within two minutes; later = moved on (fine)
REPHRASE_S = 60.0           # "the same request again in other words" only counts within a minute
REPHRASE_AT = 0.72          # MiniLM similarity of a rephrase to the request before it
APPLY_AT = 0.90             # a redo lesson fires only for nearly the same words…
COLLIDE_AT = 0.86           # …and is refused when a benchmark sentence for another route is this close
MAX_ACTIVE = 100

FAILED = {"corrected", "complained", "rephrased"}

# Handlers whose actions are safe to run again from a learned rewrite (cf. dialogue.REPEATABLE). Never: deleting or
# moving files, messages to the phone, locking or sleeping the laptop, the webcam, routines (they run many steps).
REDO_ROUTES = {"browser", "media keys", "window control", "open app", "music", "alarms", "time", "calendar",
               "tasks", "capture", "system status", "study mode", "mode", "your day", "briefing", "lectures",
               "where in your material", "library overview", "course formula", "exam planner", "mock exam"}

# Turns whose reply is not a real answer to grade (the lesson module's own turns, feedback turns).
_UNGRADED_ROUTES = {"lessons", "not for ARYA (feedback)", "retried after 'it didn't work'", "corrections memory"}

_STOP = {"the", "of", "and", "for", "a", "an", "to", "in", "on", "with", "my", "our", "&"}


# ── Storage ──────────────────────────────────────────────────────────────────

def _db_path() -> Path:
    base = Path(os.getenv("ARYA_DATA_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "ARYA")
    return base / "lessons.db"


def _db() -> sqlite3.Connection:
    p = DB_OVERRIDE or _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, at REAL, said TEXT, understood TEXT, "
              "route TEXT, reply TEXT, ms INTEGER, source TEXT, p REAL, asked INTEGER DEFAULT 0, "
              "lesson_id INTEGER, outcome TEXT, why TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS lessons (id INTEGER PRIMARY KEY, kind TEXT, trig TEXT, target TEXT, "
              "route TEXT, from_route TEXT, status TEXT, why TEXT, created REAL, seen INTEGER DEFAULT 1, "
              "applied INTEGER DEFAULT 0, worked INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, last_used REAL, "
              "embedding BLOB)")
    return c


# ── Similarity (MiniLM, already loaded for the knowledge index; tests swap in their own) ─────────────────────

def _embed_default(text: str) -> np.ndarray:
    from arya.core.embedder import embed_sync
    return embed_sync(text)


embed = _embed_default
_cache: dict[str, np.ndarray] = {}


def _vec(text: str) -> np.ndarray:
    key = _norm(text)
    v = _cache.get(key)
    if v is None:
        v = np.asarray(embed(key), dtype=np.float32)
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = v
    return v


def similarity(a: str, b: str) -> float:
    return float(_vec(a) @ _vec(b))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'+-]", " ", (text or "").lower())).strip()


_NUMBER_WORDS = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
                 "twelve", "fifteen", "twenty", "thirty", "forty", "fifty", "sixty", "ninety", "hundred", "half",
                 "quarter", "first", "second", "third", "last", "next", "previous"}


def numbers(text: str) -> list[str]:
    """The numbers in a request, digits and words: a lesson for "a timer for 1 hour" must not set 1 hour when
    you ask for 20 minutes."""
    words = _norm(text).split()
    return sorted([w for w in words if re.fullmatch(r"\d+(?:[.:]\d+)?", w) or w in _NUMBER_WORDS])


# ── Outcome of the previous turn, from your next move ────────────────────────

_CORRECTED = re.compile(
    r"^\W*(?:(?:hey|arya|nj)\W+)?(?:no|nope|nah|wrong|not (?:that|this|what i (?:meant|asked|said))|"
    r"that'?s (?:wrong|not (?:it|right|what i (?:meant|asked|said)))|i (?:meant|mean|said|asked)|"
    r"(?:you )?(?:misunderstood|got it wrong))\b", re.IGNORECASE)
_BARE_NO = re.compile(r"^\W*(?:no|nope|nah|no thanks|no thank you|not now|no,? (?:that'?s|it'?s) (?:fine|ok|okay|"
                      r"all)|no,? no)\W*$", re.IGNORECASE)
# "No, I'm speaking of model context protocol." / "No, I meant play lofi beats" / "I was asking about the other one"
_MEANT = re.compile(
    r"^\W*(?:(?:no|nope|nah|not that|wrong)\W+)*(?:"
    r"(?:i'?m|i am|i was)\s+(?:speaking|talking|asking)\s+(?:of|about)"
    r"|i\s+(?:meant|mean)(?:\s+to\s+say)?"
    r"|(?:what\s+)?i\s+(?:said|asked)\s+(?:was|is|for)"
    r")\W+(?P<y>.+?)\W*$", re.IGNORECASE | re.DOTALL)


def _complaint(message: str) -> bool:
    try:
        from arya.core.llm import _COMPLAINT
        return bool(_COMPLAINT.match(message))
    except Exception:
        return False


def _not_for_you(message: str) -> bool:
    try:
        from arya.core.addressee import not_for_you
        return not_for_you(message)
    except Exception:
        return False


def outcome(prev: sqlite3.Row | dict | None, message: str, now: float, pending: bool = False) -> tuple[str, str]:
    """(outcome, why) of the previous turn, judged from what you say now."""
    if prev is None:
        return "none", "no earlier turn"
    gap = now - float(prev["at"])
    if gap > RECENT_S:
        return "ok", "moved on"
    if _not_for_you(message):
        return "not_for_me", "that wasn't for ARYA"
    if _complaint(message):
        return "complained", "said it didn't work"
    if pending or prev["asked"]:
        # "No." / "No, the Gmail one" after "Which tab?" is an answer, not a correction — and never a lesson.
        return "ok", "answered ARYA's question"
    if _CORRECTED.match(message) and not _BARE_NO.match(message):
        return "corrected", "corrected ARYA"
    if _BARE_NO.match(message):
        return "corrected", "said no"
    if gap <= REPHRASE_S and _norm(message) != _norm(prev["said"]) and len(_norm(message).split()) >= 2:
        try:
            if similarity(message, prev["understood"] or prev["said"]) >= REPHRASE_AT:
                return "rephrased", "asked again in other words"
        except Exception:
            pass
    return "ok", "carried on"


# ── Meaning lessons ──────────────────────────────────────────────────────────

_DEFINE = [
    re.compile(r"^\W*(?:(?:remember|note)(?: that)?\W+)?(?:when i say|by)\s+[\"'“]?(?P<x>[\w+.&-][\w +.&-]{0,30}?)"
               r"[\"'”]?,?\s+i\s+mean\s+(?P<y>.+?)\W*$", re.IGNORECASE),
    re.compile(r"^\W*(?:remember|note)(?: that)?\W+[\"'“]?(?P<x>[\w+.&-]{2,12})[\"'”]?\s+(?:means|stands for|"
               r"is short for)\s+(?P<y>.+?)\W*$", re.IGNORECASE),
    re.compile(r"^\W*[\"'“]?(?P<x>[A-Z][A-Z0-9]{1,6})[\"'”]?\s+(?:stands for|is short for)\s+(?P<y>.+?)\W*$"),
]


def _initials(phrase: str) -> str:
    return "".join(w[0] for w in re.findall(r"[A-Za-z][\w'-]*", phrase) if w.lower() not in _STOP).lower()


def _clean_meaning(y: str) -> str:
    y = re.sub(r"^(?:the|a|an)\s+", "", y.strip(" .,!?\"'"), flags=re.IGNORECASE)
    return y[:80]


def meaning_from_correction(prev_said: str, message: str) -> tuple[str, str] | None:
    """('MCP', 'model context protocol') when the correction spells out an acronym you used just before."""
    m = _MEANT.match(message or "")
    if not m:
        return None
    y = _clean_meaning(m.group("y"))
    want = _initials(y)
    if len(want) < 2:
        return None
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]{1,6}", prev_said or ""):
        if token.lower() == want and token.lower() not in _norm(y).split():
            return token.upper() if token.isupper() or len(token) <= 5 else token, y
    return None


def definition(message: str) -> tuple[str, str] | None:
    for rx in _DEFINE:
        m = rx.match(message or "")
        if m:
            x, y = m.group("x").strip(), _clean_meaning(m.group("y"))
            if x and y and _norm(x) != _norm(y) and len(x.split()) <= 4:
                return x, y
    return None


def _term_rx(term: str) -> re.Pattern:
    return re.compile(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", re.IGNORECASE)


def _save_meaning(c: sqlite3.Connection, term: str, meaning: str, why: str) -> int:
    old = c.execute("SELECT id FROM lessons WHERE kind='meaning' AND lower(trig)=lower(?) AND status!='forgotten'",
                    (term,)).fetchone()
    if old:
        c.execute("UPDATE lessons SET target=?, status='active', why=?, seen=seen+1, failed=0 WHERE id=?",
                  (meaning, why, old["id"]))
        return old["id"]
    cur = c.execute("INSERT INTO lessons (kind, trig, target, route, from_route, status, why, created) "
                    "VALUES ('meaning', ?, ?, '', '', 'active', ?, ?)", (term, meaning, why, time.time()))
    return cur.lastrowid


def meanings_for(message: str) -> list[tuple[str, str]]:
    if not ENABLED or not message:
        return []
    with _db() as c:
        rows = c.execute("SELECT trig, target FROM lessons WHERE kind='meaning' AND status='active' "
                         "ORDER BY seen DESC LIMIT 200").fetchall()
    return [(r["trig"], r["target"]) for r in rows if _term_rx(r["trig"]).search(message)][:4]


def prompt_block(message: str) -> str:
    """For the local model's instructions (never sent to the cloud, like your other learned memories)."""
    try:
        found = meanings_for(message)
    except Exception as exc:
        print(f"Lessons: meanings skipped ({type(exc).__name__})")
        return ""
    if not found:
        return ""
    lines = "\n".join(f"  - \"{t}\" means {m}." for t, m in found)
    return ("\n\n### The user's own words (learned from their corrections; always read them this way):\n" + lines)


# ── Redo lessons ─────────────────────────────────────────────────────────────

def _bench_sentences() -> list[tuple[str, str]]:
    """(sentence, route) pinned down by the routing and dialogue benchmarks."""
    try:
        import yaml
        here = Path(__file__).resolve().parents[1] / "eval"
        out = [(r["say"], r["route"]) for r in yaml.safe_load((here / "routes.yaml").read_text("utf-8"))["routes"]]
        for d in yaml.safe_load((here / "dialogues.yaml").read_text("utf-8"))["dialogues"]:
            out += [(t["say"], t["route"]) for t in d["turns"] if t.get("route")]
        return out
    except Exception as exc:
        print(f"Lessons: benchmark not read ({type(exc).__name__})")
        return []


_bench: dict = {"items": None, "vecs": None}


def collision(trigger: str, route: str) -> str | None:
    """A benchmark sentence the lesson would steal from the route it must go to, or None."""
    if _bench["items"] is None:
        items = _bench_sentences()
        _bench["items"] = items
        _bench["vecs"] = np.stack([_vec(s) for s, _ in items]) if items else np.zeros((0, 1), np.float32)
    if not _bench["items"]:
        return None
    sims = _bench["vecs"] @ _vec(trigger)
    for i in np.argsort(-sims)[:8]:
        say, want = _bench["items"][int(i)]
        if sims[i] < COLLIDE_AT:
            break
        if want != route and not (want == "model" and route in ("model", "model + tools")):
            return f"{say!r} must go to {want}"
    return None


def _usable_fix(turn: sqlite3.Row) -> bool:
    text = turn["understood"] or turn["said"]
    return (turn["route"] in REDO_ROUTES and len(_norm(text).split()) >= 2 and not _complaint(text)
            and not _BARE_NO.match(text) and not (turn["reply"] or "").startswith(("I couldn't", "I can't", "Sorry")))


def _trusted(turn: sqlite3.Row) -> bool:
    try:
        from arya.core.addressee import trusted
        return trusted(turn["source"], turn["p"]) is not False
    except Exception:
        return True


def _consider_redo(c: sqlite3.Connection, failed: sqlite3.Row, fix: sqlite3.Row) -> str | None:
    """A failed request followed by one that worked: keep the pair as a lesson (or a candidate)."""
    if failed["lesson_id"] or fix["lesson_id"]:
        return None                                 # a lesson was involved: graded on its own record
    if failed["route"] == fix["route"] or not _usable_fix(fix) or not (_trusted(failed) and _trusted(fix)):
        return None
    trig, target = failed["understood"] or failed["said"], fix["understood"] or fix["said"]
    if len(_norm(trig).split()) < 2 or _complaint(trig) or _norm(trig) == _norm(target):
        return None
    if numbers(trig) != numbers(target):
        return None                                 # "timer for one hour" fixed by "timer for 30 minutes": a new ask
    clash = collision(trig, fix["route"])
    if clash:
        print(f"Lessons: not learned ({trig!r} -> {fix['route']}): {clash}")
        return None
    v = _vec(trig)
    for r in c.execute("SELECT * FROM lessons WHERE kind='redo' AND status IN ('active', 'candidate') "
                       "AND route=?", (fix["route"],)).fetchall():
        if r["embedding"] is not None and float(np.frombuffer(r["embedding"], np.float32) @ v) >= APPLY_AT:
            c.execute("UPDATE lessons SET seen=seen+1, status='active', target=? WHERE id=?", (target, r["id"]))
            return f"confirmed lesson {r['id']}"
    explicit = failed["outcome"] in ("corrected", "complained")
    status = "active" if explicit else "candidate"
    if c.execute("SELECT COUNT(*) FROM lessons WHERE status='active'").fetchone()[0] >= MAX_ACTIVE:
        status = "candidate"
    c.execute("INSERT INTO lessons (kind, trig, target, route, from_route, status, why, created, embedding) "
              "VALUES ('redo', ?, ?, ?, ?, ?, ?, ?, ?)",
              (trig, target, fix["route"], failed["route"], status, failed["why"], time.time(), v.tobytes()))
    return f"{status} lesson: {trig!r} -> {target!r} ({fix['route']})"


def _grade_applied(c: sqlite3.Connection, turn: sqlite3.Row, result: str) -> None:
    if not turn["lesson_id"]:
        return
    if result in FAILED:
        c.execute("UPDATE lessons SET failed=failed+1 WHERE id=?", (turn["lesson_id"],))
        c.execute("UPDATE lessons SET status='retired' WHERE id=? AND failed>=2 AND failed>worked",
                  (turn["lesson_id"],))
    elif result == "ok":
        c.execute("UPDATE lessons SET worked=worked+1 WHERE id=?", (turn["lesson_id"],))


# ── The turn hooks (arya/core/llm.py: stream_with_tools) ─────────────────────

@dataclass
class Observation:
    ack: str = ""                  # said before the answer: "Got it, MCP means Model Context Protocol."
    redo: str | None = None        # "No, I meant play lofi beats" -> run "play lofi beats" now


def observe(message: str, pending: bool = False, now: float | None = None) -> Observation:
    """Start of a turn: grade the previous turn by this message, learn from it, and say what to do now."""
    obs = Observation()
    if not ENABLED or not message:
        return obs
    now = now or time.time()
    with _db() as c:
        recent = c.execute("SELECT * FROM turns ORDER BY id DESC LIMIT 2").fetchall()
        prev = recent[0] if recent else None
        result, why = ("none", "") if prev is None else outcome(prev, message, now, pending)
        if prev is not None and prev["outcome"] is None and prev["route"] not in _UNGRADED_ROUTES:
            c.execute("UPDATE turns SET outcome=?, why=? WHERE id=?", (result, why, prev["id"]))
            _grade_applied(c, prev, result)
            if result == "ok" and len(recent) == 2 and recent[1]["outcome"] in FAILED \
                    and float(prev["at"]) - float(recent[1]["at"]) <= RECENT_S:
                note = _consider_redo(c, c.execute("SELECT * FROM turns WHERE id=?", (recent[1]["id"],)).fetchone(),
                                      c.execute("SELECT * FROM turns WHERE id=?", (prev["id"],)).fetchone())
                if note:
                    print(f"Lessons: {note}")
        if prev is not None and result not in ("none", "not_for_me") and now - float(prev["at"]) <= RECENT_S:
            # The acronym's letters must spell the words: strong evidence even when ARYA had asked a question.
            meant = meaning_from_correction(prev["said"], message)
            if meant:
                term, meaning = meant
                _save_meaning(c, term, meaning, f"corrected after {prev['said'][:60]!r}")
                print(f"Lessons: {term} = {meaning}")
                obs.ack = f"Got it, {term} means {meaning}. I'll remember that."
                return obs
            m = _MEANT.match(message)
            if m:                                    # "No, I meant play lofi beats": run the command now
                said = m.group("y").strip()
                try:
                    from arya.core.addressee import quick_verdict
                    command = quick_verdict(said) is True
                except Exception:
                    command = False
                if command and len(said.split()) >= 2:
                    obs.redo = said
    return obs


def rewrite(message: str, now: float | None = None) -> tuple[int, str] | None:
    """(lesson id, the request that worked before) when this is a request that went wrong before, else None."""
    if not ENABLED or not message or len(_norm(message).split()) < 2:
        return None
    with _db() as c:
        rows = c.execute("SELECT * FROM lessons WHERE kind='redo' AND status='active'").fetchall()
        if not rows:
            return None
        v = _vec(message)
        best, best_sim = None, APPLY_AT
        for r in rows:
            if r["embedding"] is None:
                continue
            sim = float(np.frombuffer(r["embedding"], np.float32) @ v)
            if sim >= best_sim and numbers(message) == numbers(r["trig"]):
                best, best_sim = r, sim
        if best is None or _norm(best["target"]) == _norm(message):
            return None
        c.execute("UPDATE lessons SET applied=applied+1, last_used=? WHERE id=?", (now or time.time(), best["id"]))
        return best["id"], best["target"]


def record(said: str, understood: str, route: str | None, reply: str, ms: float, lesson_id: int | None = None,
           now: float | None = None) -> None:
    """End of a turn: one row in the journal."""
    if not ENABLED:
        return
    route = route or "model"
    try:
        from arya.core import addressee
        source, p = addressee.origin.get("source"), addressee.origin.get("p")
        asked = addressee.asks_a_real_question(reply)
    except Exception:
        source, p, asked = None, None, reply.rstrip().endswith("?")
    with _db() as c:
        if lesson_id:
            row = c.execute("SELECT route FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if row and row["route"] != route:       # the rewrite didn't land where it used to: a misfire
                c.execute("UPDATE lessons SET failed=failed+1 WHERE id=?", (lesson_id,))
                c.execute("UPDATE lessons SET status='retired' WHERE id=? AND failed>=2 AND failed>worked",
                          (lesson_id,))
        c.execute("INSERT INTO turns (at, said, understood, route, reply, ms, source, p, asked, lesson_id) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (now or time.time(), said[:500], understood[:500], route, (reply or "")[:300], int(ms), source, p,
                   int(bool(asked)), lesson_id))
        c.execute("DELETE FROM turns WHERE id < (SELECT MAX(id) FROM turns) - 20000")


# ── Report ───────────────────────────────────────────────────────────────────

def stats(days: float = 30.0, now: float | None = None) -> dict:
    """Failure and repeat-mistake rates over the journal (python -m arya.research.lessons_report)."""
    now = now or time.time()
    with _db() as c:
        turns = c.execute("SELECT * FROM turns WHERE at>=? AND outcome IS NOT NULL AND outcome NOT IN "
                          "('none', 'not_for_me') ORDER BY id", (now - days * 86400,)).fetchall()
        lessons = c.execute("SELECT * FROM lessons").fetchall()
    failures = [t for t in turns if t["outcome"] in FAILED]
    repeats, seen = 0, []
    for t in failures:
        v = _vec(t["understood"] or t["said"])
        if any(float(v @ w) >= APPLY_AT for w in seen):
            repeats += 1
        seen.append(v)
    active = [r for r in lessons if r["status"] == "active"]
    return {"turns": len(turns), "failures": len(failures), "repeats": repeats,
            "failure_rate": len(failures) / len(turns) if turns else 0.0,
            "repeat_rate": repeats / len(failures) if failures else 0.0,
            "active": len(active), "candidates": sum(r["status"] == "candidate" for r in lessons),
            "retired": sum(r["status"] == "retired" for r in lessons),
            "applied": sum(r["applied"] for r in lessons), "worked": sum(r["worked"] for r in lessons),
            "misfired": sum(r["failed"] for r in lessons),
            "by_route": _by_route(turns)}


def _by_route(turns: list) -> list[tuple[str, int, int]]:
    count: dict[str, list[int]] = {}
    for t in turns:
        n = count.setdefault(t["route"], [0, 0])
        n[0] += 1
        n[1] += t["outcome"] in FAILED
    return sorted(((r, n, f) for r, (n, f) in count.items()), key=lambda x: (-x[2], -x[1]))


# ── Voice ────────────────────────────────────────────────────────────────────

_LIST = re.compile(r"\bwhat (?:have you|did you) learn(?:ed|t)? from (?:your|my|the)? ?(?:mistakes|errors|"
                   r"fixing you)\b|\b(?:what|which|show|list)\b.{0,20}\blessons\b", re.IGNORECASE)
_HOW = re.compile(r"\bhow (?:often|many times) do you (?:repeat|make the same) (?:mistakes?|errors?)\b|"
                  r"\bare you (?:learning|getting better)\b|\bhow (?:are|is) (?:you|your) (?:learning|improving)\b",
                  re.IGNORECASE)
_FORGET_N = re.compile(r"\b(?:forget|delete|remove|drop)\s+lesson\s*(?:number\s*)?(?P<n>\d+)\b", re.IGNORECASE)
_FORGET_LAST = re.compile(r"\b(?:forget|undo|drop)\s+(?:that|the last)\s+lesson\b|\bdon'?t learn that\b",
                          re.IGNORECASE)
_FORGET_TERM = re.compile(r"\bforget what\s+[\"'“]?(?P<x>[\w+.&-]{2,30})[\"'”]?\s+(?:means|stands for)\b",
                          re.IGNORECASE)


def _describe(r: sqlite3.Row) -> str:
    if r["kind"] == "meaning":
        return f"when you say {r['trig']}, you mean {r['target']}"
    return f"\"{r['trig']}\" means: {r['target']}"


def _active() -> list[sqlite3.Row]:
    with _db() as c:
        return c.execute("SELECT * FROM lessons WHERE status='active' ORDER BY id").fetchall()


def _forget(where: str, args: tuple) -> int:
    with _db() as c:
        return c.execute(f"UPDATE lessons SET status='forgotten' WHERE status!='forgotten' AND {where}", args).rowcount


def handle(message: str) -> str | None:
    """Voice commands, and lessons you teach directly ("when I say X I mean Y"). They work even with ARYA_LESSONS=0
    (that only stops learning from and applying to your turns), so the routing benchmark can check them."""
    if not message:
        return None
    text = message.strip()
    defined = definition(text)
    if defined:
        term, meaning = defined
        with _db() as c:
            _save_meaning(c, term, meaning, "you told me")
        return f"Got it: when you say {term}, you mean {meaning}."
    m = _FORGET_N.search(text)
    if m:
        rows = _active()
        n = int(m.group("n"))
        if not 1 <= n <= len(rows):
            return f"I only have {len(rows)} lessons." if rows else "I haven't learned any lessons yet."
        _forget("id=?", (rows[n - 1]["id"],))
        return f"Forgotten: {_describe(rows[n - 1])}."
    m = _FORGET_TERM.search(text)
    if m:
        n = _forget("kind='meaning' AND lower(trig)=lower(?)", (m.group("x"),))
        return f"Okay, I've forgotten what {m.group('x')} means." if n else f"I hadn't learned what {m.group('x')} means."
    if _FORGET_LAST.search(text):
        with _db() as c:
            r = c.execute("SELECT * FROM lessons WHERE status IN ('active', 'candidate') "
                          "ORDER BY COALESCE(last_used, created) DESC LIMIT 1").fetchone()
        if not r:
            return "I haven't learned any lessons yet."
        _forget("id=?", (r["id"],))
        return f"Forgotten: {_describe(r)}."
    if _LIST.search(text):
        rows = _active()
        if not rows:
            return ("Nothing yet. When I get something wrong and you correct me, I keep the fix, so I don't make "
                    "the same mistake twice.")
        shown = rows[-8:]
        first = len(rows) - len(shown) + 1
        items = "; ".join(f"{first + i}, {_describe(r)}" for i, r in enumerate(shown))
        return (f"I've learned {len(rows)} lesson{'s' if len(rows) != 1 else ''} from my mistakes: {items}. "
                "Say \"forget lesson\" and its number to drop one.")
    if _HOW.search(text):
        s = stats()
        if not s["turns"]:
            return "I haven't watched enough of our conversations yet to say."
        repeat = (f"{s['repeats']} of them repeated an earlier mistake" if s["failures"] else "none went wrong")
        return (f"In the last 30 days, {s['failures']} of {s['turns']} answers needed fixing, and {repeat}. "
                f"I have {s['active']} lessons; they've been used {s['applied']} times and worked {s['worked']}.")
    return None
