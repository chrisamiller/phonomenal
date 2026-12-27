"""Each student's own word list: pasting words in, private words, and sprinkling them into sessions."""
import importlib

import pytest
from fastapi.testclient import TestClient

from app import custom_words, difficulty, scheduler
from app.config import load_settings
from app.store import LocalStore


def ranked_words(n=6):
    return {f"w{i}": {"id": f"w{i}", "word": f"word{i}", "sentence": "", "audio": None, "sentence_audio": None,
                      "tags": ["spellquiz-grade-1"], "rank": {"level": 3, "order": i}} for i in range(n)}


def test_parse_a_pasted_list():
    pairs, skipped = custom_words.parse("""
        bridge, We walked over the bridge.
        because
        don’t\tI don't know.
        mother-in-law - My mother-in-law visited.
        two words
        Bridge
        bridge
        123
    """)
    assert pairs == [("bridge", "We walked over the bridge."), ("because", ""), ("don't", "I don't know."),
                     ("mother-in-law", "My mother-in-law visited."), ("Bridge", "")]   # "Bridge" is a different word id
    assert [s["why"] for s in skipped] == ["not a single word (letters, apostrophes and hyphens only)", "listed twice",
                                           "not a single word (letters, apostrophes and hyphens only)"]
    with pytest.raises(ValueError):
        custom_words.parse("\n".join(f"w{i}" for i in range(custom_words.MAX_LINES + 1)))


def test_adding_words(tmp_path):
    base = LocalStore(tmp_path)
    base.put_words([{"id": "cat", "word": "cat", "sentence": "", "tags": ["k"], "audio": "cat.mp3", "sentence_audio": None},
                    {"id": "dog", "word": "dog", "sentence": "The dog barked.", "tags": ["k"], "audio": None, "sentence_audio": None}])
    lexi = base.for_student("lexi")
    r = custom_words.add(lexi, "cat, The cat sat.\ndog, A different sentence.\nzebra, Stripes!", load_settings(), by="chris")
    assert r["added"] == ["cat", "dog", "zebra"] and r["new_to_word_list"] == ["zebra"] and r["already"] == []
    words = base.all_words()
    assert words["zebra"]["private"] is True and words["zebra"]["tags"] == [custom_words.TAG]
    assert words["zebra"]["sentence"] == "Stripes!"
    assert words["cat"]["sentence"] == "The cat sat."                     # filled in: it had none
    assert words["dog"]["sentence"] == "The dog barked."                  # never replaced
    assert "private" not in words["cat"]                                  # already shared: stays shared
    assert custom_words.ids(lexi) == ["cat", "dog", "zebra"] and custom_words.entries(lexi)[0]["by"] == "chris"
    r = custom_words.add(lexi, "cat\nyak", load_settings())
    assert r["already"] == ["cat"] and r["added"] == ["yak"]
    assert custom_words.remove(lexi, ["cat", "nope"]) == 1
    assert custom_words.ids(lexi) == ["dog", "zebra", "yak"] and base.get_word("cat")   # the word stays
    assert custom_words.ids(base.for_student("sam")) == []


def test_private_words_only_go_to_students_who_have_them():
    s = load_settings()
    words = ranked_words()
    words["w5"]["private"] = True                                          # added for someone else
    info = {"level": 3, "level_open": False}
    others = scheduler.new_queue(list(words), words, {}, s, 1, info)
    assert "w5" not in others and others[0] == "w0"
    mine = {**s, "ranking": {**s["ranking"], "priority_words": frozenset({"w5", "w4"}), "priority_per_session": 2}}
    queue = scheduler.new_queue(list(words), words, {}, mine, 1, info)
    assert queue[:2] == ["w4", "w5"]                                       # her words first, whatever their level
    one = {**mine, "ranking": {**mine["ranking"], "priority_per_session": 1}}
    assert scheduler.new_queue(list(words), words, {}, one, 1, info)[0] == "w4"
    assert "w5" in scheduler.new_queue(list(words), words, {}, one, 1, info)   # the rest still come, later


def test_custom_per_session_is_a_difficulty_control():
    s = load_settings()
    assert difficulty.apply(s, {"custom": 3})["ranking"]["priority_per_session"] == 3
    with pytest.raises(ValueError):
        difficulty.check({"custom": difficulty.MAX_CUSTOM + 1}, s)


# ---------------------------------------------------------------- through the app

@pytest.fixture
def main(tmp_path, monkeypatch):
    monkeypatch.setenv("SPELLING_AUTH", "on")
    monkeypatch.setenv("SPELLING_DATA_DIR", str(tmp_path))
    import app.config
    importlib.reload(app.config)
    importlib.reload(importlib.import_module("app.auth"))
    main = importlib.reload(importlib.import_module("app.main"))
    from app import users
    s = main.base_store
    s.put_words(list(ranked_words().values()))
    users.create(s, "admin", "Admin", "owner", "owner-pw")
    users.create(s, "chris", "Chris", "teacher", "teach-pw")
    users.create(s, "rivera", "Ms Rivera", "teacher", "teach-pw")
    users.create(s, "lexi", "Lexi", "student", "lexi-pass", teachers=["chris"])
    users.create(s, "kai", "Kai", "student", "kai-pass", teachers=["rivera"])
    return main


def signed_in(main, username, password):
    c = TestClient(main.app)
    assert c.post("/api/login", json={"username": username, "password": password}).status_code == 200
    return c


def test_teacher_manages_a_students_words(main):
    t = signed_in(main, "chris", "teach-pw")
    assert t.get("/api/admin/custom-words?student=lexi").json()["words"] == []
    r = t.post("/api/admin/custom-words?student=lexi", json={"text": "okapi\nnarwhal, A narwhal has a tusk.\nword1"})
    d = r.json()
    assert r.status_code == 200 and d["added"] == ["okapi", "narwhal"] and len(d["skipped"]) == 1   # no digits
    assert [(w["word"], w["status"], w["audio"]) for w in d["words"]] == [("okapi", "new", False), ("narwhal", "new", False)]
    assert t.post("/api/admin/custom-words?student=kai", json={"text": "narwhal"}).status_code == 403
    r = t.post("/api/admin/custom-words/remove?student=lexi", json={"ids": ["okapi"]})
    assert [w["word"] for w in r.json()["words"]] == ["narwhal"]
    t.post("/api/admin/difficulty?student=lexi", json={"changes": {"custom": 2}})
    assert t.get("/api/admin/custom-words?student=lexi").json()["per_session"] == 2
    lexi = signed_in(main, "lexi", "lexi-pass")
    assert lexi.get("/api/admin/custom-words").status_code == 403


def test_her_words_come_into_her_session(main):
    t = signed_in(main, "chris", "teach-pw")
    t.post("/api/admin/custom-words?student=lexi", json={"text": "narwhal, A narwhal has a tusk."})
    lexi, kai = signed_in(main, "lexi", "lexi-pass"), signed_in(main, "kai", "kai-pass")
    mine = [c["id"] for c in lexi.post("/api/session").json()["cards"]]
    theirs = [c["id"] for c in kai.post("/api/session").json()["cards"]]
    assert "narwhal" in mine and "narwhal" not in theirs
