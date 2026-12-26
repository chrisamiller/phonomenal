"""Word Slicer: take a long word apart, then put it back together and say it.

Peel the prefix and suffix, dot the vowels, slice the root into syllables, then say the whole word.
Words come from app/slicer_words.txt. The page checks her taps itself, so it's sent everything about
each word; the server only keeps which words have come up and how saying them went.
"""
import random
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

WORDS_TXT = Path(__file__).with_name("slicer_words.txt")
PLAYS = "slicer_plays"
RESULTS = "slicer_results"
MEDIA = "slicer"            # clips for words that aren't spelling words: data/media/slicer/<word>.mp3

# Parts worth a "Good eye!" when she spots one inside a root we're keeping whole.
PREFIXES = ("un", "re", "dis", "mis", "pre", "im", "in", "ex", "de", "pro", "con", "com", "under", "over", "super",
            "non", "inter", "trans", "sub", "anti", "semi", "auto", "photo", "hyper", "ir", "il", "en", "em")
SUFFIXES = ("ly", "ful", "ing", "ed", "er", "or", "al", "ment", "able", "ant", "ance", "ive", "ize", "ion",
            "hood", "y", "ness", "less", "est", "ent", "ation", "ity", "ic", "ous", "ship", "ible", "ate", "ish")

LINE = re.compile(r"(\d) (?:([a-z]+)\+)?\[([a-z/]+)\](?:\+([a-z]+))? (.+)")


def _dots(root: str, marks: list[str]) -> list[dict]:
    """Where each vowel (or team) sits in the root, reading left to right."""
    dots, i = [], 0
    for m in marks:
        text = m.strip("()")
        i = root.index(text, i)
        dots.append({"at": i, "text": text, "silent": m != text})
        i += len(text)
    return dots


def _cuts(slices: list[str], dots: list[dict]) -> list[dict]:
    """Where each slice goes. With one consonant between two vowels (cab-in, ca-bin), a cut on either
    side of it is accepted (`also`), and the pieces then settle into the usual split."""
    root, cuts, at = "".join(slices), [], 0
    voiced = [d for d in dots if not d["silent"]]
    for piece, left, right in zip(slices, voiced, voiced[1:]):
        at += len(piece)
        start, end = left["at"] + len(left["text"]), right["at"]
        between = root[start:end]
        either = ((between in ("th", "sh", "ch", "ph") or (len(between) == 1 and between != "x"))
                  and left["text"][-1] not in "rh"      # or-der, neigh-bor: the team ends in a consonant
                  and right["text"] != "le")            # cy-cle: the consonant stays with -le
        cuts.append({"at": at, "also": (start if at == end else end) if either else None})
    return cuts


def _spoken(prefix: str, slices: list[str], suffix: str) -> list[str]:
    """The pieces for saying the word. -ed is its own beat only after t or d (con-nect-ed); otherwise
    it goes back onto the last syllable (hap-pened)."""
    if suffix == "ed" and slices[-1][-1] not in "td":
        slices, suffix = [*slices[:-1], slices[-1] + "ed"], ""
    return [p for p in (prefix, *slices, suffix) if p]


def _parse(line: str) -> dict:
    level, prefix, sliced, suffix, marks = LINE.fullmatch(line).groups(default="")
    slices = sliced.split("/")
    root = "".join(slices)
    dots = _dots(root, marks.split())
    return {"word": prefix + root + suffix, "level": int(level), "prefix": prefix, "root": root, "suffix": suffix,
            "dots": dots, "cuts": _cuts(slices, dots), "slices": slices, "say": _spoken(prefix, slices, suffix)}


@lru_cache(maxsize=1)
def _load() -> tuple[list[dict], list[dict]]:
    words, traps = [], []
    for line in WORDS_TXT.read_text(encoding="utf-8").splitlines():
        line = " ".join(line.split())
        if not line or line.startswith("#"):
            continue
        if line.startswith("trap "):
            _, word, fake = line.split()
            traps.append({"word": word, "trap": fake, "at_start": word.startswith(fake)})
        else:
            words.append(_parse(line))
    return words, traps


def words() -> list[dict]:
    return _load()[0]


def traps() -> list[dict]:
    """Words that only look as if they have a prefix or suffix."""
    return _load()[1]


def are_current(saved: list[dict]) -> bool:
    """Whether a saved session's words are all still in the file, unchanged."""
    now = {w["word"]: w for w in words() + traps()}
    return all({k: v for k, v in i.items() if k != "audio_url"} == now.get(i.get("word")) for i in saved)


def new_session(store, settings: dict, rng=random) -> dict:
    """Mostly hard words (level 3), least-played first. Some sessions open with an easier one.
    Traps are mixed in anywhere but first."""
    plays = Counter(p["word"] for p in store.records(PLAYS))
    least_played = sorted(words(), key=lambda w: (plays[w["word"]], rng.random()))
    easier = [w for w in least_played if w["level"] < 3][:rng.random() < settings["easier_word_chance"]]
    hard = [w for w in least_played if w["level"] == 3]
    picks = (easier + hard)[:settings["words_per_session"]]
    fakes = sorted(traps(), key=lambda t: (plays[t["word"]], rng.random()))[:settings["traps_per_session"]]
    for t in fakes:
        picks.insert(rng.randint(min(1, len(picks)), len(picks)), t)
    sid = uuid.uuid4().hex[:10]
    store.append(PLAYS, [{"session": sid, "word": w["word"]} for w in picks])
    return {"session": sid, "items": picks}


def clip_name(word: str) -> str:
    return f"{MEDIA}/{word}.mp3"


def clips(store, items: list[dict]) -> dict[str, str]:
    """The media file for each word that has one: its spelling clip, or one made for this game."""
    spelling = {w["word"]: w["audio"] for w in store.all_words().values() if w["audio"]}
    found = {w["word"]: spelling.get(w["word"]) for w in items}
    return {w: clip or clip_name(w) for w, clip in found.items() if clip or store.has_media(clip_name(w))}


def missing_clips(store) -> list[str]:
    items = words() + traps()
    have = clips(store, items)
    return [w["word"] for w in items if w["word"] not in have]


def said(store, session_id: str, word: str, got_it: bool, attempt: int, clean: bool | None = None) -> None:
    """Her own answer to "Did you get it right?", for the grown-ups' page. It never affects credits.
    `clean`: the page saw no wrong taps while she took the word apart (for the Clean Cut achievement)."""
    if word not in {w["word"] for w in words()}:
        raise ValueError("unknown word")
    store.append(RESULTS, [{"session": session_id, "word": word, "got_it": got_it, "attempt": attempt,
                            "clean": bool(clean), "ts": datetime.now(timezone.utc).isoformat()}])


def report(store, limit: int = 50) -> list[dict]:
    """One row for each time she said a word, newest first: how many tries, and whether she got it."""
    rows = {}
    for r in store.records(RESULTS):
        key = (r["session"], r["word"])
        rows.pop(key, None)                 # keep the latest answer, in the order of the latest answers
        rows[key] = {"ts": r["ts"], "word": r["word"], "got_it": r["got_it"], "tries": r["attempt"]}
    return list(rows.values())[-limit:][::-1]
