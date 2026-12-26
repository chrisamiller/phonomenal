"""The same behaviour from LocalStore and FirestoreStore (against an in-memory stand-in for Firestore)."""
import importlib
import json

import pytest
from fastapi.testclient import TestClient

from app.store import FirestoreStore, LocalStore, check_dump


class FakeSnap:
    def __init__(self, id, data):
        self.id, self._data = id, data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class FakeDoc:
    def __init__(self, db, coll, id):
        self.db, self.coll, self.id = db, coll, id

    def get(self):
        self.db.reads += 1
        return FakeSnap(self.id, self.db.data.get(self.coll, {}).get(self.id))


class FakeColl:
    def __init__(self, db, id):
        self.db, self.id = db, id

    def document(self, id):
        return FakeDoc(self.db, self.id, id)

    def stream(self):
        docs = self.db.data.get(self.id, {})
        self.db.reads += len(docs)
        return [FakeSnap(k, v) for k, v in sorted(docs.items())]


class FakeBatch:
    def __init__(self, db):
        self.db, self.ops = db, []

    def set(self, ref, data):
        self.ops.append((ref, data))

    def delete(self, ref):
        self.ops.append((ref, None))

    def commit(self):
        assert len(self.ops) <= 500, "Firestore allows 500 writes per batch"
        for ref, data in self.ops:
            coll = self.db.data.setdefault(ref.coll, {})
            if data is None:
                coll.pop(ref.id, None)
            else:
                assert all(not isinstance(v, (list, dict)) for v in data.values())
                coll[ref.id] = dict(data)
        self.db.data = {k: v for k, v in self.db.data.items() if v}


class FakeFirestore:
    project = "test-project"

    def __init__(self):
        self.data, self.reads = {}, 0

    def collection(self, id):
        return FakeColl(self, id)

    def collections(self):
        return [FakeColl(self, k) for k in self.data]

    def batch(self):
        return FakeBatch(self)


@pytest.fixture(params=["local", "firestore"])
def store(request, tmp_path):
    return LocalStore(tmp_path) if request.param == "local" else FirestoreStore(FakeFirestore(), tmp_path)


def test_store_contract(store):
    store.put_words([{"id": "cat", "word": "cat", "phonics": {"phonemes": [["K"], ["AE"], ["T"]]}}])
    assert store.get_word("cat")["phonics"]["phonemes"] == [["K"], ["AE"], ["T"]]   # lists of lists survive
    lexi = store.for_student("lexi")
    lexi.save_review({"id": "cat", "streak": 1}, {"id": "cat", "correct": True})
    lexi.save_review({"id": "cat", "streak": 2}, {"id": "cat", "correct": True, "n": 2})
    assert lexi.get_progress("cat")["streak"] == 2 and [r.get("n") for r in lexi.reviews()] == [None, 2]
    lexi.put_meta({"practice_day": 3})
    assert lexi.get_meta() == {"practice_day": 3}
    lexi.put_docs("missions", [{"id": "2026-10-31", "done": {}}])
    assert lexi.get_doc("missions", "2026-10-31") == {"id": "2026-10-31", "done": {}} and lexi.docs("nope") == {}
    lexi.append("ledger", [{"amount": 10}, {"amount": -5}])
    lexi.append("ledger", [{"amount": 1}])
    assert [r["amount"] for r in lexi.records("ledger")] == [10, -5, 1]
    store.put_words([{"id": "dog", "word": "dog"}])
    lexi.put_progress([{"id": "dog", "streak": 1}])
    store.delete_words(["dog", "nope"])
    assert store.get_word("dog") is None and store.get_word("cat") and lexi.get_progress("dog") is None
    assert lexi.get_word("cat")["word"] == "cat"                 # words are shared
    # Copies, not the stored objects.
    store.get_word("cat")["word"] = "dog"
    assert store.get_word("cat")["word"] == "cat"


def test_students_are_kept_apart(store):
    store.put_words([{"id": "cat", "word": "cat"}])
    lexi, sam = store.for_student("lexi"), store.for_student("sam")
    lexi.save_review({"id": "cat", "streak": 1}, {"id": "cat", "correct": True})
    lexi.put_meta({"practice_day": 4})
    lexi.put_docs("missions", [{"id": "d1"}])
    lexi.append("ledger", [{"amount": 50}])
    assert sam.all_progress() == {} and sam.reviews() == [] and sam.get_meta() == {}
    assert sam.docs("missions") == {} and sam.records("ledger") == []
    # Shared docs are the same for everyone.
    lexi.put_docs("prompts", [{"id": "p1", "text": "Write about a dragon."}])
    assert sam.get_doc("prompts", "p1")["text"] == "Write about a dragon."
    assert store.docs("prompts") == lexi.docs("prompts")
    with pytest.raises(ValueError):
        store.docs("missions")                                    # per-student data needs a student
    with pytest.raises(ValueError):
        store.for_student("Lexi__x")
    sam.put_meta({"practice_day": 1})
    assert store.students() == ["lexi", "sam"]
    store.delete_words(["cat"])
    assert lexi.all_progress() == {} and len(lexi.reviews()) == 1   # answers stay in the history


def test_student_backup_restores_into_one_student(store):
    store.put_words([{"id": "cat", "word": "cat"}])
    lexi, sam = store.for_student("lexi"), store.for_student("sam")
    lexi.append("ledger", [{"amount": 50}])
    sam.append("ledger", [{"amount": 5}])
    backup = lexi.dump()
    assert backup["student"] == "lexi" and backup["words"] and backup["logs"]["ledger"] == [{"amount": 50}]
    sam.load_dump(backup)                                         # e.g. a copy of lexi's data for testing
    assert sam.records("ledger") == [{"amount": 50}] and lexi.records("ledger") == [{"amount": 50}]
    lexi.load_dump({"words": {}})                                 # an empty backup: start fresh
    assert lexi.records("ledger") == [] and store.get_word("cat")   # words aren't touched


def _legacy(store):
    """Single-user data as it was stored before there were students."""
    old = {"version": 1, "words": {"cat": {"id": "cat", "word": "cat"}},
           "progress": {"cat": {"id": "cat", "streak": 2}}, "reviews": [{"id": "cat", "correct": True}],
           "meta": {"practice_day": 7},
           "docs": {"prompts": {"p1": {"id": "p1"}}, "missions": {"d1": {"id": "d1"}}, "inventory": {"items": {"id": "items"}}},
           "logs": {"ledger": [{"amount": 3}, {"amount": 4}]}}
    if isinstance(store, FirestoreStore):
        w = store._write
        w("words", old["words"]); w("progress", old["progress"]); w("reviews", {"0": old["reviews"][0]})
        w("meta", {"meta": old["meta"]}); w("docs__prompts", old["docs"]["prompts"])
        w("docs__missions", old["docs"]["missions"]); w("docs__inventory", old["docs"]["inventory"])
        w("log__ledger", {"0": {"amount": 3}, "1": {"amount": 4}})
        return store
    (store.data_dir / "db.json").write_text(json.dumps(old))
    return LocalStore(store.data_dir)


def test_migrating_single_user_data(store):
    store = _legacy(store)
    assert store.needs_migration()
    with pytest.raises((RuntimeError, ValueError)) if not isinstance(store, FirestoreStore) else _nothing():
        store.for_student("lexi").get_meta()                    # local: refuses to mix old and new
    assert store.dump()["students"]["lexi"]["meta"] == {"practice_day": 7}   # backups already show the new shape
    store.migrate("lexi")
    assert not store.needs_migration() and store.students() == ["lexi"]
    lexi = store.for_student("lexi")
    assert lexi.get_progress("cat")["streak"] == 2 and lexi.get_meta() == {"practice_day": 7}
    assert lexi.docs("missions") == {"d1": {"id": "d1"}} and lexi.get_doc("inventory", "items")
    assert [r["amount"] for r in lexi.records("ledger")] == [3, 4] and lexi.reviews() == [{"id": "cat", "correct": True}]
    assert store.docs("prompts") == {"p1": {"id": "p1"}} and store.get_word("cat")
    assert store.for_student("sam").all_progress() == {}


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_old_backups_still_restore():
    old = {"words": {"cat": {}}, "progress": {"cat": {"id": "cat"}}, "docs": {"ranking": {"config": {}}, "missions": {}},
           "logs": {"ledger": [{"amount": 1}]}}
    new = check_dump(old, "lexi")
    assert new["docs"] == {"ranking": {"config": {}}} and new["students"]["lexi"]["logs"]["ledger"] == [{"amount": 1}]
    assert check_dump({"words": {"cat": {}}})["students"] == {}   # just words: nobody's data yet
    with pytest.raises(ValueError):
        check_dump({**old, "students": {"lexi": {}}}, "lexi")   # can't tell which lexi is meant


def test_backup_round_trip_between_stores(tmp_path):
    local = LocalStore(tmp_path / "a")
    local.put_words([{"id": f"w{i}", "word": f"w{i}"} for i in range(900)])   # more than one Firestore batch
    local.put_docs("prompts", [{"id": "p1"}])
    for sid in ("lexi", "sam"):
        s = local.for_student(sid)
        s.save_review({"id": "w1", "streak": 1}, {"id": "w1", "correct": True})
        s.put_meta({"practice_day": 5})
        s.put_docs("missions", [{"id": "d1"}])
        s.append("ledger", [{"amount": a} for a in (3, 1, 2)])
    cloud = FirestoreStore(FakeFirestore(), tmp_path / "b")
    cloud.for_student("old").put_docs("stale", [{"id": "old"}])
    cloud.load_dump(local.dump())
    assert cloud.students() == ["lexi", "sam"]                   # restore replaces everything
    assert check_dump(cloud.dump()) == check_dump(local.dump())
    lexi = cloud.for_student("lexi")
    assert [r["amount"] for r in lexi.records("ledger")] == [3, 1, 2]
    lexi.append("ledger", [{"amount": 9}])                       # new records sort after restored ones
    assert [r["amount"] for r in lexi.records("ledger")] == [3, 1, 2, 9]
    back = LocalStore(tmp_path / "c")
    back.load_dump(cloud.dump())
    assert back.dump()["students"]["lexi"]["logs"]["ledger"][-1] == {"amount": 9}
    assert back.dump()["students"]["sam"]["logs"]["ledger"][-1] == {"amount": 2}


def test_firestore_cache_sees_other_processes(tmp_path):
    db = FakeFirestore()
    server, cli = FirestoreStore(db, tmp_path), FirestoreStore(db, tmp_path)
    server.put_words([{"id": "a", "word": "a"}])
    assert set(server.all_words()) == {"a"}
    reads = db.reads
    server.all_words()
    assert db.reads - reads == 1                              # cached: just the version check
    cli.put_words([{"id": "b", "word": "b"}])                 # e.g. `add` run from the Mac
    assert set(server.all_words()) == {"a", "b"}


def test_backup_download_and_cli_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("SPELLING_DATA_DIR", str(tmp_path))
    import app.config
    importlib.reload(app.config)
    main = importlib.reload(importlib.import_module("app.main"))
    main.store.put_words([{"id": "cat", "word": "cat"}])
    main.store.append("ledger", [{"amount": 7}])
    main.base_store.for_student("sam").append("ledger", [{"amount": 1}])
    r = TestClient(main.app).get("/api/backup")              # the progress page's backup: just this student
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "sam" not in r.text
    backup = tmp_path / "backup.json"
    backup.write_text(r.text)

    main.store.put_words([{"id": "dog", "word": "dog"}])
    main.store.append("ledger", [{"amount": 100}])
    from app import cli
    cli.restore_backup(main.base_store, backup, yes=True, student=main.current_student())
    assert set(main.store.all_words()) == {"cat", "dog"}       # only her data: words stay
    assert main.store.records("ledger") == [{"amount": 7}]
    assert main.base_store.for_student("sam").records("ledger") == [{"amount": 1}]
    cli.restore_backup(main.base_store, backup, yes=True)    # everything: words too, and sam is gone
    assert set(main.store.all_words()) == {"cat"} and main.base_store.students() == [main.current_student()]
    saved = sorted(tmp_path.glob("db.backup-before-restore-*.json"))
    assert saved and "dog" in json.loads(saved[-1].read_text())["words"]
    with pytest.raises(ValueError):
        check_dump({"not": "a backup"})


def test_cli_migrate(tmp_path, capsys):
    from app import cli
    store = _legacy(LocalStore(tmp_path))
    cli.migrate_multiuser(store, "lexi", yes=True)
    assert store.students() == ["lexi"] and list(tmp_path.glob("db.backup-before-multiuser-*.json"))
    cli.migrate_multiuser(store, "lexi", yes=True)
    assert "Nothing to move" in capsys.readouterr().out
