"""Word Radar: spot the spelling that looks right.

Two kinds of round, kept in separate blocks so each has one clear goal:

  A  "Real or Sound-Alike"    a real spelling against one that sounds the same
  B  "English or Impossible"  two made-up words, one of which breaks the rules

The pairs are in radar_words.txt (see the notes there for the format). Each
frequency has four tiers, and moves between them on its own: the tier is worked
out from the saved answers, so nothing extra is stored.
"""

from __future__ import annotations

import random
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

WORDS_FILE = Path(__file__).with_name("radar_words.txt")
RESULTS = "radar_results"
MEDIA = "radar"
FREQUENCIES = ("A", "B")
FREQUENCY_NAMES = {"A": "Real or Sound-Alike", "B": "English or Impossible"}
TIERS = {1: "Signal", 2: "Interference", 3: "Heavy Static", 4: "Deep Space"}

HEADER = re.compile(r"^\[([AB]) ([1-4])\]$")
FOIL = re.compile(r"^([a-z]*)\[([a-z]+)\]([a-z]*)$")

DEFAULTS = {
    "pairs_per_frequency": 12,
    "review_per_frequency": 3,
    "start_tier": 1,
    "window": 10,
    "up_at": 0.8,
    "down_at": 0.5,
}


def options(settings: dict) -> dict:
    return {**DEFAULTS, **settings.get("radar", {})}


def _pair(text: str, tag: str, sentence: str) -> dict:
    """One "right foil" entry, with the chunk that tells them apart in each as [from, to]."""
    parts = text.split()
    match = FOIL.match(parts[1]) if len(parts) == 2 else None
    if not match:
        raise ValueError(f"radar_words.txt: can't read the pair {text!r}")
    word = parts[0]
    before, wrong, after = match.groups()
    end = len(word) - len(after)
    if not (word.startswith(before) and word.endswith(after) and len(before) < end):
        raise ValueError(f"radar_words.txt: the brackets don't fit in {text!r}")
    good = word[len(before):end]
    for name, value in (("good", good), ("bad", wrong), ("word", word)):
        tag = tag.replace("{" + name + "}", value)
    return {
        "word": word,
        "foil": before + wrong + after,
        "good": [len(before), end],
        "bad": [len(before), len(before) + len(wrong)],
        "tag": tag,
        "sentence": sentence,
    }


@lru_cache(maxsize=1)
def all_pairs() -> tuple[dict, ...]:
    pairs, freq, tier = [], None, None
    for line in WORDS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if header := HEADER.match(line):
            freq, tier = header[1], int(header[2])
            continue
        fields = [f.strip() for f in line.split("|")]
        if freq is None or len(fields) not in (2, 3):
            raise ValueError(f"radar_words.txt: can't read the line {line!r}")
        sentence = fields[2] if len(fields) == 3 else ""
        for text in fields[1].split(","):
            pairs.append({"freq": freq, "tier": tier, **_pair(text.strip(), fields[0], sentence)})
    return tuple(pairs)


@lru_cache(maxsize=1)
def _by_key() -> dict:
    return {(p["freq"], p["word"]): p for p in all_pairs()}


def find(freq: str, word: str) -> dict | None:
    return _by_key().get((freq, word))


def are_current(items: list[dict]) -> bool:
    """Whether a saved session's pairs are all still in the list, unchanged."""
    return all(
        (now := find(i.get("freq"), i.get("word"))) and all(i.get(k) == v for k, v in now.items())
        for i in items
    )


# ---- which tier she's on ----


def current_tier(records: list[dict], freq: str, opts: dict) -> int:
    """Replay the answers: mostly right over a full window moves up a tier,
    half wrong moves down, and either one starts a fresh window."""
    tier = min(4, max(1, opts["start_tier"]))
    recent: list[bool] = []
    for r in records:
        if r["freq"] != freq or r["tier"] != tier:
            continue
        recent = [*recent, r["right"]][-opts["window"]:]
        if len(recent) < opts["window"]:
            continue
        share = sum(recent) / len(recent)
        if share >= opts["up_at"] and tier < 4:
            tier, recent = tier + 1, []
        elif share <= opts["down_at"] and tier > 1:
            tier, recent = tier - 1, []
    return tier


def tiers(records: list[dict], settings: dict) -> dict:
    opts = options(settings)
    return {
        f: {"tier": (t := current_tier(records, f, opts)), "name": TIERS[t]} for f in FREQUENCIES
    }


# ---- a session ----


def clip_name(word: str) -> str:
    return f"{MEDIA}/{word}.mp3"


def clips(store, words: list[str]) -> dict[str, str]:
    """Recorded clip for each word that has one, reusing the spelling clips."""
    spelling = {w["word"]: w["audio"] for w in store.all_words().values() if w["audio"]}
    found = {}
    for word in words:
        if word in spelling:
            found[word] = spelling[word]
        elif store.has_media(clip_name(word)):
            found[word] = clip_name(word)
    return found


def missing_clips(store) -> list[str]:
    """Real words only: the made-up ones (B) are never said aloud."""
    words = list(dict.fromkeys(p["word"] for p in all_pairs() if p["freq"] == "A"))
    have = clips(store, words)
    return [w for w in words if w not in have]


def _block(records: list[dict], freq: str, tier: int, opts: dict, rng) -> list[dict]:
    mine = [r for r in records if r["freq"] == freq]
    plays = Counter(r["word"] for r in mine)
    latest = {r["word"]: r for r in mine}
    missed = [w for w, r in latest.items() if not r["right"] and find(freq, w)]
    missed.sort(key=lambda w: latest[w]["ts"], reverse=True)
    size = opts["pairs_per_frequency"]
    chosen = [find(freq, w) for w in missed[: min(opts["review_per_frequency"], size)]]
    taken = {p["word"] for p in chosen}
    fresh = [
        p for p in all_pairs() if p["freq"] == freq and p["tier"] == tier and p["word"] not in taken
    ]
    rng.shuffle(fresh)
    fresh.sort(key=lambda p: plays[p["word"]])
    chosen += fresh[: size - len(chosen)]
    rng.shuffle(chosen)
    return chosen


def new_session(store, settings: dict, rng=random) -> dict:
    opts, records = options(settings), store.records(RESULTS)
    now = tiers(records, settings)
    items = [p for f in FREQUENCIES for p in _block(records, f, now[f]["tier"], opts, rng)]
    have = clips(store, [p["word"] for p in items if p["freq"] == "A"])
    return {
        "session": uuid.uuid4().hex[:10],
        "tiers": now,
        "items": [
            {**p, "audio_url": store.media_url(have.get(p["word"]))}
            for p in items
        ],
    }


def record(store, session: str, freq: str, word: str, right: bool) -> None:
    """Her first answer to a pair. It sets the tier and what comes back, never credits."""
    pair = find(freq, word)
    if not pair:
        raise ValueError(f"{word!r} is not a Word Radar word")
    store.append(RESULTS, [{
        "session": session, "freq": freq, "tier": pair["tier"],
        "word": word, "right": right, "ts": datetime.now(timezone.utc).isoformat(),
    }])


# ---- progress page ----


def report(store, settings: dict) -> dict:
    records = store.records(RESULTS)
    now = tiers(records, settings)
    counts: dict = defaultdict(lambda: [0, 0])
    for r in records:
        counts[r["freq"], r["tier"]][0] += 1
        counts[r["freq"], r["tier"]][1] += r["right"]
    rows = [
        {
            "freq": FREQUENCY_NAMES[f],
            "tier": t,
            "name": TIERS[t],
            "current": now[f]["tier"] == t,
            "answered": counts[f, t][0],
            "right": counts[f, t][1],
        }
        for f in FREQUENCIES
        for t in TIERS
        if counts[f, t][0] or now[f]["tier"] == t
    ]
    misses = [
        {"freq": FREQUENCY_NAMES[r["freq"]], "word": r["word"], "foil": pair["foil"],
         "tag": pair["tag"], "ts": r["ts"]}
        for r in reversed(records)
        if not r["right"] and (pair := find(r["freq"], r["word"]))
    ]
    return {"tiers": rows, "misses": misses[:12]}
