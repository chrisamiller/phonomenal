"""Each student's own word list: words a teacher picks for them, sprinkled into their sessions.

The list lives in the student's data (docs "profile", document "custom_words"). Up to [ranking]
priority_per_session of its new words (the student's "custom" difficulty control) come into each session,
whatever their level.

Teachers add words by pasting a list: one word per line, optionally followed by a sentence after a comma, tab
or " - " ("bridge, We walked over the bridge."). Words already in the shared word list are just added to the
student's list. New ones join the shared list marked private: they're only introduced to students who have
them on their own list, so one student's words don't turn up for everyone. A sentence never replaces one a word
already has. New words have no audio clip until `generate-audio` runs; until then the app uses the browser's voice.
"""
import re

from . import ranking, scheduler
from .scheduler import utcnow
from .words import new_word, word_id

PROFILE, DOC = "profile", "custom_words"
TAG = "teacher-added"
MAX_LINES = 200
WORD = re.compile(r"[A-Za-z][A-Za-z'’-]{0,29}")


# ---------------------------------------------------------------- the list

def entries(store) -> list[dict]:
    """[{id, added, by}] in the order they were added."""
    return list((store.get_doc(PROFILE, DOC) or {}).get("words", []))


def ids(store) -> list[str]:
    return [e["id"] for e in entries(store)]


def _save(store, items: list[dict]) -> None:
    store.put_docs(PROFILE, [{"id": DOC, "words": items}])


def apply(settings: dict, store) -> dict:
    """settings with this student's list as priority words (only [ranking] is copied)."""
    mine = ids(store)
    if not mine:
        return settings
    return {**settings, "ranking": {**settings["ranking"], "priority_words": frozenset(mine)}}


def remove(store, word_ids: list[str]) -> int:
    """Take words off the student's list (the words, and the student's progress on them, stay)."""
    drop = set(word_ids)
    items = entries(store)
    kept = [e for e in items if e["id"] not in drop]
    _save(store, kept)
    return len(items) - len(kept)


# ---------------------------------------------------------------- pasting a list

def parse(text: str) -> tuple[list[tuple[str, str]], list[dict]]:
    """(word, sentence) pairs from pasted text, and the lines that were skipped (with why)."""
    found, skipped, seen = [], [], set()
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) > MAX_LINES:
        raise ValueError(f"That's {len(lines)} lines; paste up to {MAX_LINES} at a time.")
    for line in lines:
        parts = re.split(r"\t|,| - | – ", line, maxsplit=1)
        word = parts[0].strip().strip(".").replace("’", "'")
        sentence = parts[1].strip() if len(parts) > 1 else ""
        if not WORD.fullmatch(word):
            skipped.append({"line": line, "why": "not a single word (letters, apostrophes and hyphens only)"})
        elif word_id(word) in seen:
            skipped.append({"line": line, "why": "listed twice"})
        else:
            seen.add(word_id(word))
            found.append((word, sentence))
    return found, skipped


def add(store, text: str, settings: dict, by: str | None = None) -> dict:
    """Add pasted words to the student's list. Returns what happened, for the teacher."""
    pairs, skipped = parse(text)
    words = store.all_words()
    mine = {e["id"] for e in entries(store)}
    new_words, changed, added, added_ids, already = [], [], [], [], []
    for text_word, sentence in pairs:
        wid = word_id(text_word)
        w = words.get(wid)
        is_new = w is None
        if is_new:
            w = words[wid] = {**new_word(text_word, [TAG]), "private": True}
            new_words.append(w)
        if sentence and not w.get("sentence"):
            w["sentence"], w["sentence_audio"], w["sentence_audio_source"] = sentence, None, None
            if not is_new:
                changed.append(w)
        if wid in mine:
            already.append(w["word"])
        else:
            added.append(w["word"])
            added_ids.append(wid)
            mine.add(wid)
    if new_words or changed:
        store.put_words(new_words + changed)
    ranked = ranking.rank_missing(store, settings) if new_words else 0
    now = utcnow().isoformat()
    _save(store, entries(store) + [{"id": wid, "added": now, "by": by} for wid in added_ids])
    return {"added": added, "already": already, "new_to_word_list": [w["word"] for w in new_words],
            "ranked": ranked, "skipped": skipped}


# ---------------------------------------------------------------- the teacher's view

def listing(store) -> list[dict]:
    words, progress = store.all_words(), store.all_progress()
    meta = store.get_meta() or scheduler.new_meta()
    day = scheduler.current_day(meta, scheduler.today())
    out = []
    for e in entries(store):
        w = words.get(e["id"])
        if not w:
            continue
        out.append({"id": e["id"], "word": w["word"], "sentence": w.get("sentence", ""),
                    "status": scheduler.status(progress.get(e["id"]), day),
                    "level": (w.get("rank") or {}).get("level"), "audio": bool(w.get("audio")),
                    "added": e.get("added"), "by": e.get("by")})
    return out
