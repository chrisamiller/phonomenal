"""Word records in the shared word list: ids and new entries (used by the command-line tools and the app)."""
import re

from .scheduler import utcnow


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def word_id(word: str) -> str:
    # Case matters for some words ("May" the month vs "may").
    return ("cap-" if word[:1].isupper() else "") + slug(word)


def new_word(word: str, tags: list[str]) -> dict:
    return {"id": word_id(word), "word": word, "sentence": "", "audio": None, "audio_source": None,
            "sentence_audio": None, "sentence_audio_source": None, "tags": tags, "added": utcnow().isoformat()}
