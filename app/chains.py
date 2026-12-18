"""Word chains: each word is one sound away from the one before it.

Say it out loud: a page for grown-ups to use with her. She reads a chain aloud, one word at a time. Chains come from
app/sound_change_chains.csv and include nonsense words (marked * in the file).
Change the word: she hears which word to change the current one into, and types it.
Chains come from app/word_chains.txt and are real words only.
"""
import csv
import random
import uuid
from collections import Counter
from functools import lru_cache
from pathlib import Path

from . import phonics, ranking

SAY_CSV = Path(__file__).with_name("sound_change_chains.csv")
CHANGE_TXT = Path(__file__).with_name("word_chains.txt")
PLAYS = "chain_plays"
RESULTS = "change_results"
WORD_COLUMNS = ("Start", "Word 2", "Word 3", "Word 4", "Word 5", "End")


@lru_cache(maxsize=1)
def say_chains() -> list[list[str]]:
    with open(SAY_CSV, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    top = next(i for i, r in enumerate(rows) if "Start" in r)     # a note sits above the header row
    cols = [rows[top].index(c) for c in WORD_COLUMNS]
    return [[r[c].strip().rstrip("*") for c in cols] for r in rows[top + 1:] if any(r)]


@lru_cache(maxsize=1)
def change_chains() -> list[list[str]]:
    lines = CHANGE_TXT.read_text(encoding="utf-8").splitlines()
    return [line.split() for line in lines if line.strip() and not line.startswith("#")]


def are_current(saved: list[list[dict]]) -> bool:
    """Whether a saved session's chains are all still in the file."""
    return all([w["word"] for w in c] in change_chains() for c in saved)


def new_session(store, game: str, count: int, rng=random) -> dict:
    """`count` chains, the least-played first so they all come round before any repeats."""
    chains = say_chains() if game == "say" else change_chains()
    plays = Counter(p["chain"] for p in store.records(PLAYS) if p["game"] == game)
    picks = sorted(chains, key=lambda c: (plays[" ".join(c)], rng.random()))[:count]
    sid = uuid.uuid4().hex[:10]
    store.append(PLAYS, [{"session": sid, "game": game, "chain": " ".join(c)} for c in picks])
    return {"session": sid, "chains": picks}


def is_one_sound_apart(a: list, b: list) -> bool:
    """One phoneme swapped, added or taken away."""
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    return len(long) - len(short) == 1 and any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _silent_e(pairs: list[tuple[str, str]]) -> bool:
    """a_e as in cake, or an e riding on the last consonant as in goose and have."""
    return any("_e" in g or (g.endswith("e") and p.split()[-1] not in ranking.VOWEL_PHONES) for g, p in pairs)


def is_one_change(a: str, b: str) -> bool:
    """One sound changes, and so does the spelling in just one place. Every other sound keeps its letters
    (not catch to coach: tch becomes ch), and a silent e neither comes nor goes (not flute to float)."""
    d = phonics.cmudict()
    pa, pb = ranking.spell_pairs(a, d), ranking.spell_pairs(b, d)
    return bool(pa and pb and is_one_sound_apart(d[a], d[b]) and is_one_sound_apart(pa, pb)
                and _silent_e(pa) == _silent_e(pb))


def _sounds_same(a: str, b: str) -> bool:
    try:
        d = phonics.cmudict()
    except FileNotFoundError:
        return False
    return a in d and d[a] == d.get(b)


def check(store, session_id: str, start: str, target: str, typed: str, attempt: int) -> dict:
    if not any(step == (start, target) for c in change_chains() for step in zip(c, c[1:])):
        raise ValueError("unknown word change")
    answer = typed.strip().lower()
    correct = answer == target
    # "steel" for "steal": the sounds are right, so it isn't a miss. She's asked for the other spelling.
    homophone = not correct and _sounds_same(answer, target)
    store.append(RESULTS, [{"session": session_id, "from": start, "target": target, "typed": answer,
                            "attempt": attempt, "correct": correct, "homophone": homophone}])
    return {"correct": correct, "homophone": homophone}
