"""Each student's difficulty controls, the new-student setup, and recommendations."""
import importlib

import pytest
from fastapi.testclient import TestClient

from app import difficulty
from app.config import load_settings
from app.store import LocalStore

# Levels 1-5 drawn from grade 1, 1, 3, 3 and 5 word lists.
GRADE_TAGS = {1: "spellquiz-grade-1", 2: "spellquiz-grade-1", 3: "spellquiz-grade-3", 4: "spellquiz-grade-3",
              5: "spellquiz-grade-5"}


def words(n_per_level=4):
    return {f"w{lv}-{i}": {"id": f"w{lv}-{i}", "word": f"w{lv}x{i}", "sentence": "", "audio": None,
                           "sentence_audio": None, "tags": [GRADE_TAGS[lv]], "rank": {"level": lv, "order": lv * 100 + i}}
            for lv in GRADE_TAGS for i in range(n_per_level)}


def answers(store, right: int, wrong: int, day: int = 1):
    """First-try answers to different words on one practice day."""
    store.put_meta({"practice_day": day, "last_practice_date": None})
    for i in range(right + wrong):
        store.save_review({"id": f"a{i}"}, {"id": f"a{i}", "day": day, "correct": i < right, "ts": "2026-12-01T10:00:00+00:00"})


def test_controls_override_settings():
    s = load_settings()
    out = difficulty.apply(s, {"level": 5, "size": 10, "new": 3, "extras": 1})
    spread = s["ranking"]["preview_max_level"] - s["ranking"]["start_level"]
    assert out["ranking"]["start_level"] == 5 and out["ranking"]["preview_max_level"] == 5 + spread
    assert out["session"]["size"] == 10 and out["session"]["max_new_per_session"] == 3
    ratio = s["session"]["max_new_per_day"] / s["session"]["max_new_per_session"]
    assert out["session"]["max_new_per_day"] == round(3 * ratio)
    assert out["mission"]["min_extras"] == out["mission"]["max_extras"] == 1
    assert load_settings()["session"]["size"] == s["session"]["size"]       # settings themselves are untouched
    assert difficulty.apply(s, {"level": 10})["ranking"]["preview_max_level"] == 10   # capped at the top level
    with pytest.raises(ValueError):
        difficulty.check({"size": 99}, s)
    with pytest.raises(ValueError):
        difficulty.check({"speed": 1}, s)


def test_grade_picks_the_closest_level():
    s = load_settings()
    w = words()
    assert difficulty.level_for_grade(w, s, 0) == 1                          # K: the easiest
    assert difficulty.level_for_grade(w, s, 1) == 1
    assert difficulty.level_for_grade(w, s, 3) == 3                          # the easier of 3 and 4
    assert difficulty.level_for_grade(w, s, 5) == 5
    assert difficulty.level_labels(w, s)[3] == "about 3rd grade"
    setup = difficulty.from_setup(w, s, grade=3, size=10, extras=1)
    assert setup == {"level": 3, "size": 10, "new": 3, "extras": 1}


def test_recommendations(tmp_path):
    s = load_settings()
    store = LocalStore(tmp_path).for_student("lexi")
    store.put_words(list(words().values()))
    assert difficulty.recommend(store, s)["state"] == "not_enough"
    answers(store, right=10, wrong=10)
    r = difficulty.recommend(store, s)
    assert r["state"] == "not_enough"                                        # 20 < 30 answers
    answers(store, right=15, wrong=25, day=2)                                # now 40 first tries... plus day 1
    r = difficulty.recommend(store, s)
    assert r["state"] == "struggling" and [list(t["change"]) for t in r["suggestions"]] == [["new"], ["size"], ["level"]]
    difficulty.save(store, r["suggestions"][0]["change"], s)
    assert difficulty.current(store, s)["new"] == s["session"]["max_new_per_session"] - 2


def test_coasting_and_going_well(tmp_path):
    s = load_settings()
    store = LocalStore(tmp_path).for_student("lexi")
    store.put_words(list(words().values()))
    answers(store, right=40, wrong=0)
    r = difficulty.recommend(store, s)
    assert r["state"] == "coasting" and r["suggestions"][0]["change"] == {"new": s["session"]["max_new_per_session"] + 2}
    other = LocalStore(tmp_path / "b").for_student("sam")
    answers(other, right=34, wrong=6)                                        # 85%
    assert difficulty.recommend(other, s)["state"] == "ok"


def test_old_answers_and_retries_dont_count(tmp_path):
    s = load_settings()
    store = LocalStore(tmp_path).for_student("lexi")
    answers(store, right=0, wrong=40, day=1)                                 # long ago
    store.put_meta({"practice_day": 20})
    assert difficulty.accuracy(store, s)["answers"] == 0
    store.save_review({"id": "x"}, {"id": "x", "day": 20, "correct": False})
    store.save_review({"id": "x"}, {"id": "x", "day": 20, "correct": True})   # the retry after a miss
    assert difficulty.accuracy(store, s)["answers"] == 1 and difficulty.accuracy(store, s)["right"] == 0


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
    s.put_words(list(words().values()))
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


def test_teacher_changes_a_students_controls(main):
    t = signed_in(main, "chris", "teach-pw")
    d = t.get("/api/admin/difficulty?student=lexi").json()
    assert d["own"] == {} and d["controls"] == d["defaults"] and d["recommendations"]["state"] == "not_enough"
    assert {"level": 3, "label": "about 3rd grade"} in d["levels"]
    r = t.post("/api/admin/difficulty?student=lexi", json={"changes": {"extras": 1, "size": 10}})
    assert r.status_code == 200 and r.json()["own"] == {"extras": 1, "size": 10}
    assert t.post("/api/admin/difficulty?student=lexi", json={"changes": {"size": 99}}).status_code == 400
    assert t.get("/api/admin/difficulty?student=kai").status_code == 403
    assert t.post("/api/admin/difficulty?student=kai", json={"changes": {"size": 10}}).status_code == 403
    # She now picks one activity, not two.
    lexi = signed_in(main, "lexi", "lexi-pass")
    home = lexi.get("/api/home").json()
    assert home["min_extras"] == home["max_extras"] == 1
    assert lexi.post("/api/mission/choose", json={"extras": ["split", "match"]}).status_code == 400
    assert lexi.post("/api/mission/choose", json={"extras": ["split"]}).status_code == 200
    assert lexi.post("/api/admin/difficulty", json={"changes": {"size": 30}}).status_code == 403   # not hers to change
    r = t.post("/api/admin/difficulty?student=lexi", json={"changes": {"extras": None, "size": None}})
    assert r.json()["own"] == {}


def test_new_student_setup(main):
    t = signed_in(main, "chris", "teach-pw")
    r = t.post("/api/admin/students", json={"name": "Mia", "username": "mia", "password": "mia-pass",
                                            "setup": {"grade": 5, "size": 10, "extras": 3, "tz": "America/Denver"}})
    assert r.status_code == 200 and r.json()["student"]["tz"] == "America/Denver"
    d = t.get("/api/admin/difficulty?student=mia").json()
    assert d["own"] == {"level": 5, "size": 10, "new": 3, "extras": 3}
    bad = t.post("/api/admin/students", json={"name": "X", "username": "x1", "password": "xxxxxxxx", "setup": {"tz": "Nope/Nope"}})
    assert bad.status_code == 400
    from app import users
    assert users.get(main.base_store, "x1") is None                         # nothing half-made


def test_demo_starts_at_about_third_grade(main):
    from app import users
    demo = users.create_demo(main.base_store, "demo-pass")
    student = main.base_store.for_student("demo")
    assert difficulty.get(student)["level"] == difficulty.level_for_grade(main.base_store.all_words(), load_settings(), 3)
    users.reset_demo(main.base_store, demo)                                 # still there after a reset
    assert difficulty.get(student)["level"] == 3
