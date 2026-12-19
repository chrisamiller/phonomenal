from datetime import date, timedelta

import pytest

from tests.test_gamification import client  # noqa: F401  (fixture)

EXTRAS = ["writing", "split", "match", "change", "slicer", "radar"]
WEDNESDAY = date(2026, 11, 4)


@pytest.fixture
def week(client, monkeypatch):  # noqa: F811
    """A Wednesday; `played` finishes activities on Monday of that week (or on another day)."""
    c, main = client
    monkeypatch.setattr(main.missions, "today", lambda: WEDNESDAY)

    def played(plays, days_ago=2):
        d = WEDNESDAY - timedelta(days=days_ago)
        main.store.put_docs("missions", [{
            "id": d.isoformat(), "iso_week": main.economy.iso_week(d), "chosen": ["spelling"],
            "done": {a: "x" for a in plays}, "plays": plays, "completed_at": None, "returning": False}])
    return c, main, played


def offered(c):
    h = c.get("/api/home").json()
    return h["options"], h["required"]


def choose(c, *extras):
    return c.post("/api/mission/choose", json={"extras": list(extras)}).status_code


def test_all_offered_at_first_and_last_week_is_forgotten(week):
    c, _, played = week
    played({a: 2 for a in EXTRAS}, days_ago=3)      # Sunday
    assert offered(c) == (EXTRAS, [])
    assert choose(c, "split") == 400 and choose(c, "split", "match", "radar") == 400
    assert choose(c, "split", "match") == 200


def test_played_twice_is_not_offered(week):
    c, _, played = week
    played({"spelling": 2, "split": 1, "match": 2})
    played({"split": 1}, days_ago=1)                # twice, over two days
    assert offered(c) == (["writing", "change", "slicer", "radar"], [])
    assert choose(c, "split", "writing") == 400 and choose(c, "change", "writing") == 200


def test_last_two_are_required(week):
    c, _, played = week
    played({"split": 2, "match": 2, "change": 2, "slicer": 3, "radar": 1})
    assert offered(c) == (["writing", "radar"], ["writing", "radar"])
    assert choose(c, "writing", "split") == 400 and choose(c, "radar", "writing") == 200


def test_last_one_is_required_and_the_rest_fill_in(week):
    c, _, played = week
    played({a: 2 for a in EXTRAS if a != "radar"})
    assert offered(c) == (EXTRAS, ["radar"])
    assert choose(c, "writing", "split") == 400 and choose(c, "split", "radar") == 200


def test_none_left_offers_everything(week):
    c, _, played = week
    played({a: 2 for a in EXTRAS})
    assert offered(c) == (EXTRAS, []) and choose(c, "split", "radar") == 200


def test_writing_without_prompts_is_never_required(week):
    c, main, played = week
    main.store.put_docs("prompts", [{**p, "status": "removed"} for p in main.store.docs("prompts").values()])
    played({a: 2 for a in EXTRAS if a not in ("writing", "radar")})
    assert offered(c) == (EXTRAS[1:], ["radar"])


def test_bonus_plays_count_and_old_missions_count_once(week):
    c, main, played = week
    assert choose(c, "split", "match") == 200
    c.post("/api/split/finish")
    assert main.missions.week_plays(main.store) == {"split": 1}
    c.post("/api/split/finish")
    assert main.missions.week_plays(main.store) == {"split": 2}
    assert c.get("/api/home").json()["mission"]["chosen"] == ["spelling", "split", "match"]
    m = main.missions.get_today(main.store)
    m.pop("plays")                                  # finished before plays were counted
    main.store.put_docs("missions", [m])
    c.post("/api/split/finish")
    assert main.missions.week_plays(main.store) == {"split": 2}
