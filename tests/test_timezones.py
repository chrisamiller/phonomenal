"""Time zones: "today" follows the student's zone (their own, else their teacher's, else the default)."""
import importlib
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

# 25 hours apart, so they're always on different dates, whenever the tests run.
AHEAD, BEHIND = "Pacific/Kiritimati", "Pacific/Pago_Pago"


def date_in(tz):
    return datetime.now(ZoneInfo(tz)).date().isoformat()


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
    users.create(s, "admin", "Admin", "owner", "owner-pw")
    users.create(s, "chris", "Chris", "teacher", "teach-pw")
    users.create(s, "lexi", "Lexi", "student", "lexi-pass", teachers=["chris"])
    users.create(s, "sam", "Sam", "student", "sam-pass", teachers=["chris"])
    return main


def signed_in(main, username, password):
    c = TestClient(main.app)
    assert c.post("/api/login", json={"username": username, "password": password}).status_code == 200
    return c


def today_shown(client, query=""):
    return next(d["date"] for d in client.get("/api/home" + query).json()["week"]["days"] if d["today"])


def test_default_and_precedence(main):
    from app import scheduler, users
    s = main.base_store
    assert users.timezone_for(s, "lexi") == ("America/Chicago", "default")
    users.set_timezone(s, "chris", AHEAD)
    assert users.timezone_for(s, "lexi") == (AHEAD, "teacher chris")       # the teacher's zone is the default
    users.set_timezone(s, "lexi", BEHIND)
    assert users.timezone_for(s, "lexi") == (BEHIND, "student")
    users.set_timezone(s, "lexi", None)
    assert users.timezone_for(s, "lexi") == (AHEAD, "teacher chris")
    with pytest.raises(ValueError):
        users.set_timezone(s, "lexi", "Mars/Olympus_Mons")
    assert scheduler.today().isoformat() == date_in("America/Chicago")     # outside a request: the default


def test_each_student_has_their_own_today(main):
    from app import users
    users.set_timezone(main.base_store, "lexi", AHEAD)
    users.set_timezone(main.base_store, "sam", BEHIND)
    lexi, sam = signed_in(main, "lexi", "lexi-pass"), signed_in(main, "sam", "sam-pass")
    assert today_shown(lexi) == date_in(AHEAD) and today_shown(sam) == date_in(BEHIND)
    # A mission chosen today is today's in her zone, so it's on her date.
    lexi.post("/api/mission/choose", json={"extras": ["split", "match"]})
    assert main.base_store.for_student("lexi").get_doc("missions", date_in(AHEAD))
    # Credits are dated in her zone too.
    from app import economy
    with_tz = main.scheduler.use_timezone(AHEAD)
    try:
        economy.award(main.base_store.for_student("lexi"), "test", 5)
    finally:
        main.scheduler.reset_timezone(with_tz)
    assert main.base_store.for_student("lexi").records("ledger")[-1]["date"] == date_in(AHEAD)


def test_teacher_sees_the_students_days(main):
    from app import users
    users.set_timezone(main.base_store, "chris", BEHIND)                  # the teacher's own zone...
    users.set_timezone(main.base_store, "lexi", AHEAD)                    # ...doesn't change hers
    t = signed_in(main, "chris", "teach-pw")
    me = t.get("/api/me?student=lexi").json()
    assert me["timezone"] == {"tz": AHEAD, "source": "student"}
    assert t.get("/api/me?student=sam").json()["timezone"] == {"tz": BEHIND, "source": "teacher chris"}


def test_who_can_change_time_zones(main):
    from app import users
    users.create(main.base_store, "rivera", "Ms Rivera", "teacher", "teach-pw")
    users.create(main.base_store, "kai", "Kai", "student", "kai-pass", teachers=["rivera"])
    t = signed_in(main, "chris", "teach-pw")
    assert t.post("/api/admin/timezone", json={"username": "lexi", "tz": AHEAD}).status_code == 200
    assert t.post("/api/admin/timezone", json={"username": "chris", "tz": BEHIND}).status_code == 200
    assert t.post("/api/admin/timezone", json={"username": "kai", "tz": AHEAD}).status_code == 403
    assert t.post("/api/admin/timezone", json={"username": "rivera", "tz": AHEAD}).status_code == 403
    assert t.post("/api/admin/timezone", json={"username": "lexi", "tz": "Nowhere/Land"}).status_code == 400
    assert t.post("/api/admin/timezone", json={"username": "lexi", "tz": None}).status_code == 200
    assert "tz" not in users.get(main.base_store, "lexi")
    lexi = signed_in(main, "lexi", "lexi-pass")
    assert lexi.post("/api/admin/timezone", json={"username": "lexi", "tz": AHEAD}).status_code == 403
    owner = signed_in(main, "admin", "owner-pw")
    assert owner.post("/api/admin/timezone", json={"username": "kai", "tz": AHEAD}).status_code == 200


def test_cli_time_zone(main, capsys):
    from app import cli, users
    cli.main(["user", "tz", "chris", AHEAD])
    cli.main(["user", "tz", "lexi"])
    assert "from teacher chris" in capsys.readouterr().out
    cli.main(["user", "tz", "lexi", BEHIND])
    assert users.get(main.base_store, "lexi")["tz"] == BEHIND
    cli.main(["user", "tz", "lexi", "default"])
    assert "tz" not in users.get(main.base_store, "lexi")
    with pytest.raises(SystemExit):
        cli.main(["user", "tz", "lexi", "Nowhere/Land"])
