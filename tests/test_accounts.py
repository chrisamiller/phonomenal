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
    users.create(s, "lexi", "Lexi", "student", "lexi-pass", teachers=["rivera"])
    users.create(s, "sam", "Sam", "student", "sam-pass", teachers=["rivera"])
    users.create(s, "kai", "Kai", "student", "kai-pass", teachers=["okafor"])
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
    lexi, home = signed_in(school, "lexi", "lexi-pass")
    sam, _ = signed_in(school, "Sam", "sam-pass")                            # names ignore case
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
    lexi, _ = signed_in(school, "lexi", "lexi-pass")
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
    r = t.post("/api/admin/students", json={"name": "Mia", "username": "Mia", "password": "mia-pass"})
    assert r.status_code == 200 and r.json()["student"]["teachers"] == ["okafor"]
    assert [s["id"] for s in t.get("/api/me").json()["students"]] == ["kai", "mia"]
    assert t.post("/api/admin/students", json={"name": "X", "username": "sam", "password": "xxxxxxxx"}).status_code == 400
    assert t.post("/api/admin/students", json={"name": "X", "username": "no spaces", "password": "xxxxxxxx"}).status_code == 400
    mia, home = signed_in(school, "mia", "mia-pass")
    assert home == "/" and mia.get("/api/balance").json()["balance"] == 0
    assert t.post("/api/admin/teachers", json={"name": "T", "username": "t2", "password": "xxxxxxxx"}).status_code == 403


def test_password_changes(school):
    lexi, _ = signed_in(school, "lexi", "lexi-pass")
    t, _ = signed_in(school, "rivera", "teach-pw")
    assert t.post("/api/admin/password", json={"username": "kai", "password": "new-pass"}).status_code == 403
    assert t.post("/api/admin/password", json={"username": "lexi", "password": "new-pass"}).status_code == 200
    assert lexi.get("/api/home").status_code == 401                       # her other devices are signed out
    signed_in(school, "lexi", "new-pass")
    # Your own password: this device stays signed in.
    assert t.post("/api/admin/password", json={"username": "rivera", "password": "teach-pw2"}).status_code == 200
    assert t.get("/api/me").status_code == 200
    signed_in(school, "rivera", "teach-pw2")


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
    users.create_demo(school.base_store, "demo-pass")
    demo, home = signed_in(school, "demo", "demo-pass")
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
        cli.main(["user", "add", "sam", "--role", "student", "--password", "sam-pass"])   # owner first
    cli.main(["user", "add", "chris", "--role", "owner", "--name", "Chris", "--password", "owner-pw"])
    cli.main(["user", "add", "rivera", "--role", "teacher", "--password", "teach-pw"])
    cli.main(["user", "add", "sam", "--role", "student", "--teacher", "rivera", "--password", "sam-pass"])
    cli.main(["user", "role", "rivera", "owner"])
    assert users.get(s, "rivera")["role"] == "owner"
    cli.main(["user", "role", "rivera", "teacher"])
    with pytest.raises(SystemExit):
        cli.main(["user", "role", "sam", "owner"])                         # students stay students
    cli.main(["user", "assign", "sam", "chris"])
    assert users.get(s, "sam")["teachers"] == ["chris", "rivera"]
    cli.main(["user", "password", "sam", "--password", "sam-pass2"])
    signed_in(main, "sam", "sam-pass2")
    cli.main(["user", "demo", "--password", "demo-pass"])
    cli.main(["user", "list"])
    out = capsys.readouterr().out
    assert "owner    chris" in out and "(demo)" in out
    s.for_student("sam").put_meta({"practice_day": 2})
    cli.main(["user", "remove", "sam", "--delete-data", "--yes"])
    assert users.get(s, "sam") is None and "sam" not in s.students()
    cli.main(["user", "remove", "rivera", "--yes"])
    assert users.get(s, "rivera") is None


# ---------------------------------------------------------------- password safety

def test_student_backup_has_no_accounts(school):
    for who, pw in (("rivera", "teach-pw"), ("chris", "owner-pw")):
        c, _ = signed_in(school, who, pw)
        r = c.get("/api/backup?student=sam")
        assert r.status_code == 200 and "users" not in r.json()["docs"] and "scrypt$" not in r.text
    assert "chris" in school.base_store.dump()["docs"]["users"]            # the full (command line) backup keeps them


def test_restoring_a_backup_without_accounts_keeps_them(school, tmp_path):
    import json
    from app import cli, users
    s = school.base_store
    before = users.all_users(s)
    f = tmp_path / "sam.json"
    f.write_text(json.dumps(s.for_student("sam").dump()))
    cli.restore_backup(s, f, yes=True)
    assert users.all_users(s) == before


def test_new_passwords_need_8_characters(school):
    from app import users
    t, _ = signed_in(school, "rivera", "teach-pw")
    assert t.post("/api/admin/password", json={"username": "sam", "password": "1234567"}).status_code == 400
    r = t.post("/api/admin/students", json={"name": "Mia", "username": "mia", "password": "1234567"})
    assert r.status_code == 400 and "8 characters" in r.json()["detail"]
    assert users.get(school.base_store, "mia") is None


@pytest.fixture
def no_wait(school, monkeypatch):
    async def sleep(_):
        pass
    monkeypatch.setattr(school.asyncio, "sleep", sleep)


@pytest.mark.parametrize("name", ["sam", "nobody"])                         # unknown names behave the same
def test_too_many_wrong_passwords(school, no_wait, monkeypatch, name):
    from app import auth
    c = TestClient(school.app)
    sam, _ = signed_in(school, "sam", "sam-pass")
    login = lambda n, pw: c.post("/api/login", json={"username": n, "password": pw}).status_code
    assert [login(name, "wrong") for _ in range(auth.MAX_ATTEMPTS)] == [401] * auth.MAX_ATTEMPTS
    assert login(f" {name.upper()} ", "sam-pass") == 429                    # even the right password, however it's typed
    assert login("lexi", "lexi-pass") == 200                                # other names aren't affected
    assert sam.get("/api/home").status_code == 200                          # nor are devices already signed in
    now = auth.time.monotonic()
    monkeypatch.setattr(auth.time, "monotonic", lambda: now + auth.ATTEMPT_WINDOW + 1)
    assert login(name, "sam-pass") == (200 if name == "sam" else 401)


def test_signing_in_clears_the_count(school, no_wait):
    from app import auth
    c = TestClient(school.app)
    for _ in range(2):
        for _ in range(auth.MAX_ATTEMPTS - 1):
            assert c.post("/api/login", json={"username": "sam", "password": "wrong"}).status_code == 401
        signed_in(school, "sam", "sam-pass")


def test_password_checks_are_limited_and_equal_for_unknown_names(school, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from app import auth, users
    real, lock, calls = users.hashlib.scrypt, threading.Lock(), {"now": 0, "most": 0, "all": []}

    def scrypt(*a, **k):
        with lock:
            calls["now"] += 1
            calls["most"] = max(calls["most"], calls["now"])
            calls["all"].append((k["n"], k["r"], k["p"]))
        time.sleep(0.01)
        try:
            return real(*a, **k)
        finally:
            with lock:
                calls["now"] -= 1
    monkeypatch.setattr(users.hashlib, "scrypt", scrypt)
    for name in ("sam", "nobody"):                                          # one check each, at the same cost
        calls["all"].clear()
        assert auth.login(school.base_store, {}, name, "wrong") is None
        assert calls["all"] == [users.SCRYPT]
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(lambda i: users.check_password(users.DUMMY_HASH, str(i)), range(24)))
    assert calls["most"] <= users.MAX_CHECKS
