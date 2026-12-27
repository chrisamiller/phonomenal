"""Persistence layer.

Everything the app stores goes through a store. `LocalStore` keeps metadata in a
single JSON file; `FirestoreStore` keeps it in Firestore (used on Cloud Run, see
docs/deploy-gcp.md). Both keep audio in a local media folder (on Cloud Run, a mounted
Cloud Storage bucket). `open_store()` picks one from SPELLING_STORE ("local" or "firestore").

Shared and per-student data. The word list, its audio, writing prompts and word ranking are
shared by everyone; everything else (word progress, answers, the practice-day clock, missions,
credits, the aquarium, game results...) belongs to one student. `store.for_student(id)` gives a
`StudentStore`: the same methods, with per-student data kept apart. Only the docs collections named
in SHARED_DOCS are shared, so a new collection is per-student unless it's added there.

A backup ("dump") of either store is the same JSON as data/db.json, so a backup from the
cloud can be opened locally and restored into either store (`restore-backup`):
  {"version": 2, "words": {...}, "docs": {shared collections},
   "students": {id: {"progress", "reviews", "meta", "docs", "logs"}}}
A single student's backup (StudentStore.dump, the progress page's Export backup) and backups from
before there were students use the old single-user shape: progress, reviews, meta, docs and logs at
the top. check_dump turns those into the new shape, under one student.

Data shapes:
  word:     {id, word, sentence, audio, sentence_audio, tags, added}
  progress: {id, card (fsrs dict; dates on the practice-day clock), reps, lapses,
             streak, retired, retired_at, first_review_day, last_review_day, last_review}
  review:   {id, ts, day, typed, correct, rating, spot_check}
  meta:     {practice_day, last_practice_date, return_day, counters}

Other features use two generic shapes, so a cloud store maps them directly to
collections:
  docs(coll)    keyed documents, e.g. missions (by date), prompts, projects, achievements
  records(coll) append-only logs, e.g. ledger, writing responses, split results
"""
import copy
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import config

SHARED_DOCS = frozenset({"prompts", "ranking", "users"})
PRIVATE_DOCS = frozenset({"users"})   # shared, but never in one student's backup: teachers can download those
EMPTY = {"version": 2, "words": {}, "docs": {}, "students": {}}
EMPTY_STUDENT = {"progress": {}, "reviews": [], "meta": {}, "docs": {}, "logs": {}}
STUDENT_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")   # also safe in Firestore collection names (no "__")
MIGRATE = "This data is from before there were separate students. Run: python -m app.cli migrate-multiuser"


def open_store():
    """The store chosen by SPELLING_STORE: "local" (data/db.json, the default) or "firestore"."""
    if os.environ.get("SPELLING_STORE", "local") == "firestore":
        try:
            from google.cloud import firestore
        except ImportError:
            raise SystemExit("google-cloud-firestore is not installed: .venv/bin/pip install -r requirements-cloud.txt")
        client = firestore.Client(project=os.environ.get("SPELLING_FIRESTORE_PROJECT") or None,
                                  database=os.environ.get("SPELLING_FIRESTORE_DATABASE", "(default)"))
        return FirestoreStore(client, config.DATA_DIR)
    return LocalStore(config.DATA_DIR)   # looked up now, not at import, so tests can point it elsewhere


def check_student_id(sid: str) -> str:
    if not isinstance(sid, str) or not STUDENT_ID.fullmatch(sid):
        raise ValueError(f"not a valid student id: {sid!r} (lower-case letters, digits and single dashes)")
    return sid


def _check_area(area: dict) -> dict:
    out = copy.deepcopy(EMPTY_STUDENT)
    out.update({k: copy.deepcopy(v) for k, v in (area or {}).items() if k in EMPTY_STUDENT and v is not None})
    return out


def _legacy_part(dump: dict) -> dict:
    """The single-user data at the top of an old-style backup."""
    part = {k: dump.get(k) for k in ("progress", "reviews", "meta", "logs")}
    part["docs"] = {c: d for c, d in (dump.get("docs") or {}).items() if c not in SHARED_DOCS}
    return part


def has_legacy_data(dump: dict) -> bool:
    return any(_legacy_part(dump).values())


def check_dump(dump: dict, student: str | None = None) -> dict:
    """A complete, valid backup in the current shape (missing sections become empty).

    Single-user data at the top (an old backup, or one student's backup) goes under `student`: by default,
    the student the backup came from, or for an old backup, config.default_student().
    """
    if not isinstance(dump, dict) or not isinstance(dump.get("words"), dict):
        raise ValueError("this doesn't look like a spelling backup (no words)")
    out = copy.deepcopy(EMPTY)
    out["words"] = copy.deepcopy(dump["words"])
    out["docs"] = {c: copy.deepcopy(d) for c, d in (dump.get("docs") or {}).items() if c in SHARED_DOCS}
    for sid, area in (dump.get("students") or {}).items():
        out["students"][check_student_id(sid)] = _check_area(area)
    if has_legacy_data(dump):
        sid = check_student_id(student or dump.get("student") or config.default_student())
        if sid in out["students"]:
            raise ValueError(f"this backup has single-user data and also a student called {sid!r}")
        out["students"][sid] = _check_area(_legacy_part(dump))
    return out


def describe(dump: dict) -> str:
    """A one-line summary of a backup (any shape)."""
    dump = check_dump(dump)
    who = "; ".join(f"{sid}: {len(a['progress'])} words with progress, {len(a['reviews'])} answers, "
                    f"{sum(len(v) for v in a['logs'].values())} log records, practice day {a['meta'].get('practice_day', 0)}"
                    for sid, a in sorted(dump["students"].items()))
    return f"{len(dump['words'])} words, {len(dump['students'])} students" + (f" ({who})" if who else "")


class StudentStore:
    """One student's view of a store: per-student data is theirs alone; words, media and SHARED_DOCS are shared.

    Anything not defined here (words, media, paths) comes straight from the underlying store.
    """
    def __init__(self, base, student: str):
        self.base, self.student = base, check_student_id(student)

    def __getattr__(self, name):
        return getattr(self.base, name)

    def _sid(self, coll: str) -> str | None:
        return None if coll in SHARED_DOCS else self.student

    # --- progress, answers, practice-day clock ---
    def all_progress(self) -> dict[str, dict]:
        return self.base.all_progress(self.student)

    def get_progress(self, word_id: str) -> dict | None:
        return self.base.get_progress(self.student, word_id)

    def put_progress(self, progress: list[dict]) -> None:
        self.base.put_progress(self.student, progress)

    def save_review(self, progress: dict, review: dict) -> None:
        self.base.save_review(self.student, progress, review)

    def reviews(self) -> list[dict]:
        return self.base.reviews(self.student)

    def get_meta(self) -> dict:
        return self.base.get_meta(self.student)

    def put_meta(self, meta: dict) -> None:
        self.base.put_meta(self.student, meta)

    # --- generic documents and logs ---
    def docs(self, coll: str) -> dict[str, dict]:
        return self.base.docs(coll, sid=self._sid(coll))

    def get_doc(self, coll: str, doc_id: str) -> dict | None:
        return self.base.get_doc(coll, doc_id, sid=self._sid(coll))

    def put_docs(self, coll: str, docs: list[dict]) -> None:
        self.base.put_docs(coll, docs, sid=self._sid(coll))

    def delete_docs(self, coll: str, doc_ids: list[str]) -> None:
        self.base.delete_docs(coll, doc_ids, sid=self._sid(coll))

    def records(self, coll: str) -> list[dict]:
        return self.base.records(coll, sid=self.student)

    def append(self, coll: str, recs: list[dict]) -> None:
        self.base.append(coll, recs, sid=self.student)

    # --- backups ---
    def dump(self) -> dict:
        """This student's backup, in the single-user shape (with the shared words and docs, so it opens on its own).

        Accounts (PRIVATE_DOCS) are left out: they hold everyone's password hashes."""
        full = self.base.dump()
        shared = {c: d for c, d in full["docs"].items() if c not in PRIVATE_DOCS}
        area = full["students"].get(self.student) or copy.deepcopy(EMPTY_STUDENT)
        return {"version": 1, "student": self.student, "words": full["words"],
                "progress": area["progress"], "reviews": area["reviews"], "meta": area["meta"],
                "docs": {**shared, **area["docs"]}, "logs": area["logs"]}

    def load_dump(self, dump: dict) -> None:
        """Replace this student's data with a single-user backup. Words and shared docs are left as they are."""
        self.base.replace_student(self.student, check_dump(dump, self.student)["students"].get(self.student))

    def where(self) -> str:
        return f"{self.base.where()}, student {self.student}"


class LocalStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.media_dir = self.data_dir / "media"
        self.db_path = self.data_dir / "db.json"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._mtime = None
        self._db = self._load()

    def _load(self) -> dict:
        if self.db_path.exists():
            self._mtime = self.db_path.stat().st_mtime_ns
            raw = json.loads(self.db_path.read_text())
            # Old single-user data is kept exactly as it is until `migrate-multiuser` moves it.
            return raw if has_legacy_data(raw) else check_dump(raw)
        return copy.deepcopy(EMPTY)

    def _fresh(self) -> dict:
        """Reload if another process (e.g. the CLI adding words) changed the file."""
        if self.db_path.exists() and self.db_path.stat().st_mtime_ns != self._mtime:
            self._db = self._load()
        return self._db

    def _flush(self) -> None:
        tmp = self.db_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._db, indent=1, ensure_ascii=False))
        os.replace(tmp, self.db_path)
        self._mtime = self.db_path.stat().st_mtime_ns

    def _area(self, sid: str) -> dict:
        """A student's data, created empty the first time."""
        db = self._fresh()
        if has_legacy_data(db):
            raise RuntimeError(MIGRATE)
        return db.setdefault("students", {}).setdefault(check_student_id(sid), copy.deepcopy(EMPTY_STUDENT))

    def _docs_home(self, coll: str, sid: str | None) -> dict:
        """The dict holding docs collections: shared ones at the top, the rest under the student."""
        if coll in SHARED_DOCS:
            return self._fresh().setdefault("docs", {})
        if sid is None:
            raise ValueError(f"'{coll}' belongs to a student: use store.for_student(...)")
        return self._area(sid).setdefault("docs", {})

    def for_student(self, sid: str) -> StudentStore:
        return StudentStore(self, sid)

    def students(self) -> list[str]:
        """Ids of students that have any data."""
        with self._lock:
            return sorted(self._fresh().get("students", {}))

    def needs_migration(self) -> bool:
        with self._lock:
            return has_legacy_data(self._fresh())

    def migrate(self, sid: str) -> None:
        """Move old single-user data under student `sid`."""
        with self._lock:
            self.load_dump(check_dump(self._fresh(), sid))

    # --- words (shared) ---
    def all_words(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._fresh()["words"].items()}

    def get_word(self, word_id: str) -> dict | None:
        with self._lock:
            w = self._fresh()["words"].get(word_id)
            return dict(w) if w else None

    def put_words(self, words: list[dict]) -> None:
        with self._lock:
            for w in words:
                self._fresh()["words"][w["id"]] = w
            self._flush()

    def delete_words(self, word_ids: list[str]) -> None:
        """Remove words and every student's progress on them (past answers stay in the review logs)."""
        with self._lock:
            db = self._fresh()
            for i in word_ids:
                db["words"].pop(i, None)
                for area in db.get("students", {}).values():
                    area["progress"].pop(i, None)
            self._flush()

    # --- progress (per student) ---
    def all_progress(self, sid: str) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._area(sid)["progress"].items()}

    def get_progress(self, sid: str, word_id: str) -> dict | None:
        with self._lock:
            p = self._area(sid)["progress"].get(word_id)
            return dict(p) if p else None

    def put_progress(self, sid: str, progress: list[dict]) -> None:
        """Change progress records directly (no answer logged), e.g. for one-off fixes."""
        with self._lock:
            for p in progress:
                self._area(sid)["progress"][p["id"]] = p
            self._flush()

    def save_review(self, sid: str, progress: dict, review: dict) -> None:
        """Atomically update a word's progress and append to the review log."""
        with self._lock:
            area = self._area(sid)
            area["progress"][progress["id"]] = progress
            area["reviews"].append(review)
            self._flush()

    def reviews(self, sid: str) -> list[dict]:
        with self._lock:
            return list(self._area(sid)["reviews"])

    # --- meta (practice-day clock, per student) ---
    def get_meta(self, sid: str) -> dict:
        with self._lock:
            return dict(self._area(sid).get("meta") or {})

    def put_meta(self, sid: str, meta: dict) -> None:
        with self._lock:
            self._area(sid)["meta"] = meta
            self._flush()

    # --- generic keyed documents and append-only logs ---
    def docs(self, coll: str, sid: str | None = None) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._docs_home(coll, sid).get(coll, {}).items()}

    def get_doc(self, coll: str, doc_id: str, sid: str | None = None) -> dict | None:
        with self._lock:
            d = self._docs_home(coll, sid).get(coll, {}).get(doc_id)
            return dict(d) if d else None

    def put_docs(self, coll: str, docs: list[dict], sid: str | None = None) -> None:
        with self._lock:
            c = self._docs_home(coll, sid).setdefault(coll, {})
            for d in docs:
                c[d["id"]] = d
            self._flush()

    def delete_docs(self, coll: str, doc_ids: list[str], sid: str | None = None) -> None:
        with self._lock:
            c = self._docs_home(coll, sid).setdefault(coll, {})
            for i in doc_ids:
                c.pop(i, None)
            self._flush()

    def records(self, coll: str, sid: str) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._area(sid).get("logs", {}).get(coll, [])]

    def append(self, coll: str, recs: list[dict], sid: str) -> None:
        with self._lock:
            self._area(sid).setdefault("logs", {}).setdefault(coll, []).extend(recs)
            self._flush()

    # --- backups ---
    def dump(self) -> dict:
        """Everything, in the current backup shape (old single-user data shows up under the default student)."""
        with self._lock:
            return check_dump(self._fresh())

    def raw_dump(self) -> dict:
        """Everything exactly as stored, for a safety copy before changing its shape."""
        with self._lock:
            return copy.deepcopy(self._fresh())

    def load_dump(self, dump: dict) -> None:
        """Replace everything with a backup."""
        with self._lock:
            self._db = check_dump(dump)
            self._flush()

    def replace_student(self, sid: str, area: dict | None) -> None:
        """Replace one student's data (None or empty: start them fresh)."""
        with self._lock:
            self._area(sid)
            self._fresh()["students"][sid] = _check_area(area)
            self._flush()

    def delete_student(self, sid: str) -> None:
        """Remove all of one student's data."""
        with self._lock:
            self._area(sid)
            del self._fresh()["students"][sid]
            self._flush()

    def where(self) -> str:
        return str(self.db_path)

    # --- media (shared) ---
    def save_media(self, name: str, data: bytes) -> None:
        path = self.media_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def has_media(self, name: str) -> bool:
        return (self.media_dir / name).exists()

    def media_url(self, name: str | None) -> str | None:
        return f"/media/{name}" if name else None


class FirestoreStore(LocalStore):
    """The same methods as LocalStore, backed by Firestore.

    Shared collections: words, and docs__<name> for SHARED_DOCS. Each student's collections start with
    s__<student>__: s__lexi__progress, s__lexi__reviews, s__lexi__meta (one document), s__lexi__docs__<name>
    for keyed documents and s__lexi__log__<name> for append-only logs. (Before there were students, those
    had no prefix; `migrate-multiuser` moves them.) Each document holds one record as JSON text in field
    "j", which keeps every record exactly as it is locally (Firestore can't store lists of lists).

    Each collection is cached in memory with a version token in _versions/<collection>. Every write
    sets a new token, so changes from another process (the CLI on your Mac) show up on the next read,
    and a page load costs one small read per collection instead of reading everything again.
    """
    VERSIONS = "_versions"
    BATCH = 400   # Firestore allows 500 writes per batch

    def __init__(self, client, data_dir: Path):
        self.client = client
        self.data_dir = Path(data_dir)
        self.media_dir = self.data_dir / "media"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache = {}   # collection -> (token, {doc id: record})

    # --- plumbing ---
    def _token(self, coll: str):
        snap = self.client.collection(self.VERSIONS).document(coll).get()
        return snap.to_dict().get("t") if snap.exists else None

    def _coll(self, coll: str) -> dict:
        """All records in a collection, keyed by document id (cached; refreshed when the token changes)."""
        with self._lock:
            token = self._token(coll)
            cached = self._cache.get(coll)
            if cached and cached[0] == token:
                return cached[1]
            data = {s.id: json.loads(s.to_dict()["j"]) for s in self.client.collection(coll).stream()}
            self._cache[coll] = (token, data)
            return data

    def _write(self, coll: str, records: dict[str, dict] | None = None, deletes=()) -> None:
        with self._lock:
            data = self._coll(coll)
            ops = [("set", i, r) for i, r in (records or {}).items()] + [("delete", i, None) for i in deletes]
            token = secrets.token_hex(8)
            for start in range(0, max(1, len(ops)), self.BATCH):
                batch = self.client.batch()
                for op, i, r in ops[start:start + self.BATCH]:
                    ref = self.client.collection(coll).document(i)
                    if op == "set":
                        batch.set(ref, {"j": json.dumps(r, ensure_ascii=False)})
                    else:
                        batch.delete(ref)
                if start + self.BATCH >= len(ops):   # the token goes with the last batch
                    batch.set(self.client.collection(self.VERSIONS).document(coll), {"t": token})
                batch.commit()
            for op, i, r in ops:
                if op == "set":
                    data[i] = r
                else:
                    data.pop(i, None)
            self._cache[coll] = (token, data)

    @staticmethod
    def _seq_ids(n: int) -> list[str]:
        """Ids that sort in insertion order, for append-only logs."""
        base = time.time_ns()
        return [f"{base + k:020d}-{secrets.token_hex(3)}" for k in range(n)]

    def _log(self, coll: str) -> list[dict]:
        data = self._coll(coll)
        return [data[k] for k in sorted(data)]

    @staticmethod
    def _s(sid: str, name: str) -> str:
        """A student's collection name."""
        return f"s__{check_student_id(sid)}__{name}"

    def _docs_name(self, coll: str, sid: str | None) -> str:
        if coll in SHARED_DOCS:
            return f"docs__{coll}"
        if sid is None:
            raise ValueError(f"'{coll}' belongs to a student: use store.for_student(...)")
        return self._s(sid, f"docs__{coll}")

    def _collection_names(self) -> list[str]:
        return [c.id for c in self.client.collections()]

    def students(self) -> list[str]:
        return sorted({n.split("__")[1] for n in self._collection_names() if n.startswith("s__")})

    def needs_migration(self) -> bool:
        return has_legacy_data(self._legacy_dump(self._collection_names()))

    def migrate(self, sid: str) -> None:
        with self._lock:
            self.load_dump(check_dump(self.raw_dump(), sid))

    # --- words (shared) ---
    def all_words(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._coll("words").items()}

    def get_word(self, word_id: str) -> dict | None:
        w = self._coll("words").get(word_id)
        return dict(w) if w else None

    def put_words(self, words: list[dict]) -> None:
        self._write("words", {w["id"]: w for w in words})

    def delete_words(self, word_ids: list[str]) -> None:
        with self._lock:
            self._write("words", deletes=[i for i in word_ids if i in self._coll("words")])
            for sid in self.students():
                prog = self._s(sid, "progress")
                if gone := [i for i in word_ids if i in self._coll(prog)]:
                    self._write(prog, deletes=gone)

    # --- progress, answers, meta (per student) ---
    def all_progress(self, sid: str) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._coll(self._s(sid, "progress")).items()}

    def get_progress(self, sid: str, word_id: str) -> dict | None:
        p = self._coll(self._s(sid, "progress")).get(word_id)
        return dict(p) if p else None

    def put_progress(self, sid: str, progress: list[dict]) -> None:
        self._write(self._s(sid, "progress"), {p["id"]: p for p in progress})

    def save_review(self, sid: str, progress: dict, review: dict) -> None:
        with self._lock:
            self._write(self._s(sid, "progress"), {progress["id"]: progress})
            self._write(self._s(sid, "reviews"), dict(zip(self._seq_ids(1), [review])))

    def reviews(self, sid: str) -> list[dict]:
        return [dict(r) for r in self._log(self._s(sid, "reviews"))]

    def get_meta(self, sid: str) -> dict:
        return dict(self._coll(self._s(sid, "meta")).get("meta") or {})

    def put_meta(self, sid: str, meta: dict) -> None:
        self._write(self._s(sid, "meta"), {"meta": meta})

    # --- generic documents and logs ---
    def docs(self, coll: str, sid: str | None = None) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._coll(self._docs_name(coll, sid)).items()}

    def get_doc(self, coll: str, doc_id: str, sid: str | None = None) -> dict | None:
        d = self._coll(self._docs_name(coll, sid)).get(doc_id)
        return dict(d) if d else None

    def put_docs(self, coll: str, docs: list[dict], sid: str | None = None) -> None:
        self._write(self._docs_name(coll, sid), {d["id"]: d for d in docs})

    def delete_docs(self, coll: str, doc_ids: list[str], sid: str | None = None) -> None:
        name = self._docs_name(coll, sid)
        self._write(name, deletes=[i for i in doc_ids if i in self._coll(name)])

    def records(self, coll: str, sid: str) -> list[dict]:
        return [dict(r) for r in self._log(self._s(sid, f"log__{coll}"))]

    def append(self, coll: str, recs: list[dict], sid: str) -> None:
        self._write(self._s(sid, f"log__{coll}"), dict(zip(self._seq_ids(len(recs)), recs)))

    # --- backups ---
    def _legacy_dump(self, names: list[str]) -> dict:
        """Single-user collections from before there were students (no s__ prefix)."""
        names = set(names)
        return {
            "progress": self._coll("progress") if "progress" in names else {},
            "reviews": self._log("reviews") if "reviews" in names else [],
            "meta": self._coll("meta").get("meta", {}) if "meta" in names else {},
            "docs": {n[6:]: self._coll(n) for n in names if n.startswith("docs__") and n[6:] not in SHARED_DOCS},
            "logs": {n[5:]: self._log(n) for n in names if n.startswith("log__")},
        }

    def _student_dump(self, sid: str, names: list[str]) -> dict:
        p = self._s(sid, "")
        return {
            "progress": self.all_progress(sid), "reviews": self.reviews(sid), "meta": self.get_meta(sid),
            "docs": {n[len(p) + 6:]: self._coll(n) for n in names if n.startswith(p + "docs__")},
            "logs": {n[len(p) + 5:]: self._log(n) for n in names if n.startswith(p + "log__")},
        }

    def raw_dump(self) -> dict:
        names = self._collection_names()
        legacy = self._legacy_dump(names)
        shared = {n[6:]: self._coll(n) for n in names if n.startswith("docs__") and n[6:] in SHARED_DOCS}
        return copy.deepcopy({
            **legacy, "version": 2, "words": self.all_words(), "docs": {**legacy["docs"], **shared},
            "students": {sid: self._student_dump(sid, names) for sid in self.students()},
        })

    def dump(self) -> dict:
        return check_dump(self.raw_dump())

    def _empty(self, names) -> None:
        for name in names:
            if name != self.VERSIONS:
                self._write(name, deletes=list(self._coll(name)))

    def _write_student(self, sid: str, area: dict) -> None:
        seq = lambda recs: {f"{k:020d}": r for k, r in enumerate(recs)}   # keeps their order
        if area["progress"]:
            self._write(self._s(sid, "progress"), area["progress"])
        if area["reviews"]:
            self._write(self._s(sid, "reviews"), seq(area["reviews"]))
        self._write(self._s(sid, "meta"), {"meta": area["meta"]})   # always, so the student shows up in students()
        for coll, docs in area["docs"].items():
            self._write(self._s(sid, f"docs__{coll}"), docs)
        for coll, recs in area["logs"].items():
            self._write(self._s(sid, f"log__{coll}"), seq(recs))

    def load_dump(self, dump: dict) -> None:
        """Replace everything with a backup: every collection is emptied, then refilled."""
        dump = check_dump(dump)
        with self._lock:
            self._empty(self._collection_names())
            self._write("words", dump["words"])
            for coll, docs in dump["docs"].items():
                self._write(f"docs__{coll}", docs)
            for sid, area in dump["students"].items():
                self._write_student(sid, area)

    def replace_student(self, sid: str, area: dict | None) -> None:
        with self._lock:
            self.delete_student(sid)
            self._write_student(sid, _check_area(area))

    def delete_student(self, sid: str) -> None:
        with self._lock:
            self._empty([n for n in self._collection_names() if n.startswith(self._s(sid, ""))])

    def where(self) -> str:
        return f"Firestore project {self.client.project}, database {getattr(self.client, '_database', '(default)')}"
