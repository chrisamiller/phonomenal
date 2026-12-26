"""Accounts: students, teachers, the owner and the demo; who can see what; the switch from the single sign-in."""
import importlib
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def main(tmp_path, monkeypatch):
    monkeypatch.setenv("SPELLING_AUTH", "on")
    monkeypatch.setenv("SPELLING_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SPELLING_USERNAME", "Lexi")
    monkeypatch.setenv("SPELLING_PASSWORD", "spelling")
    import app.config
    importlib.reload(app.config)
    importlib.reload(importlib.import_module("app.auth"))
    return importlib.reload(importlib.import_module("app.main"))


@pytest.fixture
def school(main):
    """An owner, two teachers, and students: lexi and sam (Ms Rivera's), kai (Mr Okafor's)."""
    from app import economy, users
    s = main.base_store
    users.create(s, "chris", "Chris", "owner", "owner-pw")
    users.create(s, "rivera", "Ms Rivera", "teacher", "teach-pw")
    users.create(s, "okafor", "Mr Okafor", "teacher", "teach-pw")
    users.create(s, "lexi", "Lexi", "student", "lexi-pw", teachers=["rivera"])
    users.create(s, "sam", "Sam", "student", "sam-pw", teachers=["rivera"])
    users.create(s, "kai", "Kai", "student", "kai-pw", teachers=["okafor"])
    economy.award(s.for_student("lexi"), "test", 50)
    economy.award(s.for_student("sam"), "test", 7)
    return main


def signed_in(main, username, password):
    c = TestClient(main.app)
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c, r.json()["home"]


def test_single_sign_in_works_until_the_first_account(main):
    from app import users
    c, home = signed_in(main, "Lexi", "spelling")
    assert home == "/" and c.get("/api/home").status_code == 200 and c.get("/api/progress").status_code == 200
    assert c.get("/api/me").json()["accounts"] is False
    users.create(main.base_store, "chris", "Chris", "owner", "owner-pw")
    assert c.get("/api/home").status_code == 401                          # the old cookie stops working
    assert TestClient(main.app).post("/api/login", json={"username": "Lexi", "password": "spelling"}).status_code == 401


def test_each_student_sees_only_their_own_data(school):
    lexi, home = signed_in(school, "lexi", "lexi-pw")
    sam, _ = signed_in(school, "Sam", "sam-pw")                            # names ignore case
    assert home == "/"
    assert lexi.get("/api/balance").json()["balance"] == 50
    assert sam.get("/api/balance").json()["balance"] == 7
    lexi.post("/api/mission/choose", json={"extras": ["split", "match"]})
    assert lexi.get("/api/home").json()["mission"]["chosen"]
    assert not sam.get("/api/home").json()["mission"].get("chosen")
    # ?student= doesn't let a student look at someone else.
    assert lexi.get("/api/balance?student=sam").json()["balance"] == 50
    assert lexi.get("/api/progress?student=sam").status_code == 403


def test_students_and_teachers_use_different_pages(school):
    lexi, _ = signed_in(school, "lexi", "lexi-pw")
    r = lexi.get("/progress", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert lexi.get("/api/progress").status_code == 403 and lexi.get("/api/admin/users").status_code == 403
    teacher, home = signed_in(school, "rivera", "teach-pw")
    assert home == "/progress"
    r = teacher.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/progress"
    assert teacher.get("/api/home").status_code == 403


def test_teachers_see_only_their_students(school):
    t, _ = signed_in(school, "rivera", "teach-pw")
    me = t.get("/api/me").json()
    assert [s["id"] for s in me["students"]] == ["lexi", "sam"] and me["student"] == "lexi"
    assert t.get("/api/economy?student=sam").json()["balance"] == 7
    assert t.get("/api/economy").json()["balance"] == 50                  # the first student by default
    assert t.get("/api/economy?student=kai").status_code == 403
    assert t.get("/api/backup?student=kai").status_code == 403
    r = t.get("/api/backup?student=sam")
    assert '"student": "sam"' in r.text
    assert "spelling-backup-sam-" in r.headers["content-disposition"]
    assert "writing-sam-" in t.get("/api/export/writing?student=sam").headers["content-disposition"]
    assert t.get("/api/admin/users").status_code == 403                   # only the owner lists everyone
    owner, _ = signed_in(school, "chris", "owner-pw")
    assert [s["id"] for s in owner.get("/api/me").json()["students"]] == ["kai", "lexi", "sam"]
    assert owner.get("/api/economy?student=kai").status_code == 200


def test_teacher_adds_a_student(school):
    t, _ = signed_in(school, "okafor", "teach-pw")
    r = t.post("/api/admin/students", json={"name": "Mia", "username": "Mia", "password": "mia-pw"})
    assert r.status_code == 200 and r.json()["student"]["teachers"] == ["okafor"]
    assert [s["id"] for s in t.get("/api/me").json()["students"]] == ["kai", "mia"]
    assert t.post("/api/admin/students", json={"name": "X", "username": "sam", "password": "xxxx"}).status_code == 400
    assert t.post("/api/admin/students", json={"name": "X", "username": "no spaces", "password": "xxxx"}).status_code == 400
    mia, home = signed_in(school, "mia", "mia-pw")
    assert home == "/" and mia.get("/api/balance").json()["balance"] == 0
    assert t.post("/api/admin/teachers", json={"name": "T", "username": "t2", "password": "xxxx"}).status_code == 403


def test_password_changes(school):
    lexi, _ = signed_in(school, "lexi", "lexi-pw")
    t, _ = signed_in(school, "rivera", "teach-pw")
    assert t.post("/api/admin/password", json={"username": "kai", "password": "new-pw"}).status_code == 403
    assert t.post("/api/admin/password", json={"username": "lexi", "password": "new-pw"}).status_code == 200
    assert lexi.get("/api/home").status_code == 401                       # her other devices are signed out
    signed_in(school, "lexi", "new-pw")
    # Your own password: this device stays signed in.
    assert t.post("/api/admin/password", json={"username": "rivera", "password": "teach-2"}).status_code == 200
    assert t.get("/api/me").status_code == 200
    signed_in(school, "rivera", "teach-2")


def test_forged_and_stale_cookies_are_rejected(school):
    c = TestClient(school.app)
    c.cookies.set("spelling_session", "chris|0|9999999999|deadbeef")
    assert c.get("/api/me").status_code == 401
    c.cookies.set("spelling_session", "lexi|9999999999|deadbeef")          # the old single sign-in shape
    assert c.get("/api/me").status_code == 401


def test_teacher_with_no_students(main):
    from app import users
    users.create(main.base_store, "chris", "Chris", "owner", "owner-pw")
    users.create(main.base_store, "new", "New Teacher", "teacher", "teach-pw")
    t, _ = signed_in(main, "new", "teach-pw")
    assert t.get("/api/me").json()["students"] == []
    assert t.get("/api/progress").status_code == 404                      # never someone else's data


def test_demo_starts_with_coins_and_resets_each_day(school, monkeypatch):
    from app import scheduler, users
    users.create_demo(school.base_store, "demo")
    demo, home = signed_in(school, "demo", "demo")
    assert home == "/" and demo.get("/api/balance").json()["balance"] == 300
    demo.post("/api/mission/choose", json={"extras": ["split", "match"]})
    assert demo.get("/api/home").json()["mission"]["chosen"]
    tomorrow = scheduler.today() + timedelta(days=1)
    monkeypatch.setattr(scheduler, "today", lambda: tomorrow)
    assert not demo.get("/api/home").json()["mission"].get("chosen")       # a fresh start
    assert demo.get("/api/balance").json()["balance"] == 300
    owner, _ = signed_in(school, "chris", "owner-pw")
    assert owner.post("/api/admin/demo/reset").status_code == 200


def test_cli_accounts(main, capsys):
    from app import cli, users
    s = main.base_store
    with pytest.raises(SystemExit):
        cli.main(["user", "add", "sam", "--role", "student", "--password", "sam-pw"])   # owner first
    cli.main(["user", "add", "chris", "--role", "owner", "--name", "Chris", "--password", "owner-pw"])
    cli.main(["user", "add", "rivera", "--role", "teacher", "--password", "teach-pw"])
    cli.main(["user", "add", "sam", "--role", "student", "--teacher", "rivera", "--password", "sam-pw"])
    cli.main(["user", "role", "rivera", "owner"])
    assert users.get(s, "rivera")["role"] == "owner"
    cli.main(["user", "role", "rivera", "teacher"])
    with pytest.raises(SystemExit):
        cli.main(["user", "role", "sam", "owner"])                         # students stay students
    cli.main(["user", "assign", "sam", "chris"])
    assert users.get(s, "sam")["teachers"] == ["chris", "rivera"]
    cli.main(["user", "password", "sam", "--password", "sam-2"])
    signed_in(main, "sam", "sam-2")
    cli.main(["user", "demo", "--password", "demo"])
    cli.main(["user", "list"])
    out = capsys.readouterr().out
    assert "owner    chris" in out and "(demo)" in out
    s.for_student("sam").put_meta({"practice_day": 2})
    cli.main(["user", "remove", "sam", "--delete-data", "--yes"])
    assert users.get(s, "sam") is None and "sam" not in s.students()
    cli.main(["user", "remove", "rivera", "--yes"])
    assert users.get(s, "rivera") is None
