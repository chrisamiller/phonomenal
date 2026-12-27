"""Accounts: students, teachers, the owner, and a demo student.

Stored in the shared "users" docs collection, one document per account, keyed by user name (lower case):
  {id, name (shown in the app), role: "student" | "teacher" | "owner", password (scrypt hash),
   sv (session version: bumped when the password changes, which signs out every device),
   teachers (students only: ids of the teachers who can see them), demo (the shared demo student),
   created, reset_on (demo only: the day it was last reset),
   tz (optional time zone, e.g. "America/Chicago": a student's own, or a teacher's default for their students)}

A student's data is kept under the same id (store.for_student(user id)).

Before any account exists, the original single sign-in from settings.toml still works, as LEGACY: it can
use every page, as the original student. Creating the first account turns it off.
"""
import hashlib
import hmac
import secrets
import threading

from . import difficulty, economy, scheduler
from .config import default_student, load_settings
from .scheduler import utcnow
from .store import STUDENT_ID

USERS = "users"
ROLES = ("student", "teacher", "owner")
LEGACY = "legacy"   # the role of the original single sign-in (no accounts yet), and of everyone when sign-in is off
MIN_PASSWORD = 8    # for new passwords; older, shorter ones still work until they're changed
SCRYPT = (2 ** 14, 8, 1)   # n, r, p: about 16 MB of memory per check
MAX_CHECKS = 2             # password checks at once, so a burst of sign-ins can't use up the server's memory
_checks = threading.BoundedSemaphore(MAX_CHECKS)
# Checked for unknown names, so they take as long to refuse as real ones. No password matches it.
DUMMY_HASH = "scrypt${}${}${}$".format(*SCRYPT) + "00" * 16 + "$" + "00" * 32


# ---------------------------------------------------------------- passwords

def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _checks:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT
    h = _scrypt(password, salt, n, r, p)
    return f"scrypt${n}${r}${p}${salt.hex()}${h.hex()}"


def check_password(stored: str | None, password: str) -> bool:
    try:
        kind, n, r, p, salt, h = (stored or "").split("$")
        got = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p))
    except ValueError:
        return False
    return kind == "scrypt" and hmac.compare_digest(got.hex(), h)


# ---------------------------------------------------------------- roles

def is_owner(user: dict) -> bool:
    return user["role"] in ("owner", LEGACY)


def is_teacher(user: dict) -> bool:
    """Teachers and the owner use the grown-ups' pages."""
    return user["role"] in ("teacher", "owner", LEGACY)


def is_student(user: dict) -> bool:
    return user["role"] in ("student", LEGACY)


def legacy_user(settings: dict | None = None) -> dict:
    settings = settings or load_settings()
    return {"id": default_student(settings), "name": settings.get("auth", {}).get("username") or "Student",
            "role": LEGACY, "sv": 0}


# ---------------------------------------------------------------- lookups

def all_users(store) -> dict[str, dict]:
    return store.docs(USERS)


def any_accounts(store) -> bool:
    return bool(all_users(store))


def get(store, uid: str) -> dict | None:
    return store.get_doc(USERS, (uid or "").strip().lower())


def students_for(store, user: dict) -> list[dict]:
    """The student accounts this user can see, by name. The owner sees every student."""
    if user["role"] == LEGACY:
        return [user]
    if is_student(user):
        return [user]
    every = [u for u in all_users(store).values() if u["role"] == "student"]
    mine = every if is_owner(user) else [u for u in every if user["id"] in u.get("teachers", [])]
    return sorted(mine, key=lambda u: (u.get("demo", False), u["name"].lower()))


def can_see(store, user: dict, sid: str) -> bool:
    return any(s["id"] == sid for s in students_for(store, user))


def public(user: dict) -> dict:
    """What the browser may know about an account."""
    return {k: user[k] for k in ("id", "name", "role", "demo", "teachers", "created", "tz") if k in user}


# ---------------------------------------------------------------- changes

def check_username(uid: str) -> str:
    uid = (uid or "").strip().lower()
    if not STUDENT_ID.fullmatch(uid) or len(uid) > 30:
        raise ValueError("User names can use lower-case letters, numbers and dashes (like sam or sam-b), up to 30 characters.")
    return uid


def _check_password(password: str) -> str:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Passwords need at least {MIN_PASSWORD} characters.")
    return password


def create(store, uid: str, name: str, role: str, password: str, teachers=(), demo: bool = False) -> dict:
    uid = check_username(uid)
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if get(store, uid):
        raise ValueError(f"There's already an account called {uid}.")
    user = {"id": uid, "name": (name or "").strip() or uid.capitalize(), "role": role,
            "password": hash_password(_check_password(password)), "sv": 0, "created": utcnow().isoformat()}
    if role == "student":
        user["teachers"] = sorted({check_username(t) for t in teachers})
        if demo:
            user["demo"] = True
    store.put_docs(USERS, [user])
    return user


def set_password(store, uid: str, password: str) -> dict:
    user = get(store, uid)
    if not user:
        raise ValueError(f"No account called {uid}.")
    user.update(password=hash_password(_check_password(password)), sv=user.get("sv", 0) + 1)
    store.put_docs(USERS, [user])
    return user


def assign(store, student: str, teacher: str, add: bool = True) -> dict:
    s, t = get(store, student), get(store, teacher)
    if not s or s["role"] != "student":
        raise ValueError(f"No student called {student}.")
    if not t or t["role"] not in ("teacher", "owner"):
        raise ValueError(f"No teacher called {teacher}.")
    ts = set(s.get("teachers", []))
    ts = ts | {t["id"]} if add else ts - {t["id"]}
    s["teachers"] = sorted(ts)
    store.put_docs(USERS, [s])
    return s


def set_role(store, uid: str, role: str) -> dict:
    """Switch an account between teacher and owner (students stay students: their data is a student's)."""
    user = get(store, uid)
    if not user:
        raise ValueError(f"No account called {uid}.")
    if role not in ("teacher", "owner") or user["role"] == "student":
        raise ValueError("Only teachers and owners can change role, to teacher or owner.")
    user["role"] = role
    store.put_docs(USERS, [user])
    return user


def set_timezone(store, uid: str, tz: str | None) -> dict:
    """Set an account's time zone, or with None/"" go back to the usual one (their teacher's, or the default)."""
    user = get(store, uid)
    if not user:
        raise ValueError(f"No account called {uid}.")
    if tz:
        user["tz"] = scheduler.check_timezone(tz.strip())
    else:
        user.pop("tz", None)
    store.put_docs(USERS, [user])
    return user


def timezone_for(store, sid: str | None, settings: dict | None = None) -> tuple[str, str]:
    """The time zone a student's days follow, and where it comes from ("student", "teacher <id>" or "default")."""
    student = get(store, sid) if sid else None
    if student and student.get("tz"):
        return student["tz"], "student"
    for t in (student or {}).get("teachers", []):
        if (teacher := get(store, t)) and teacher.get("tz"):
            return teacher["tz"], f"teacher {teacher['id']}"
    return scheduler.default_timezone(settings), "default"


def remove(store, uid: str) -> None:
    """Delete an account. A student's data stays (store.delete_student removes it)."""
    user = get(store, uid)
    if not user:
        raise ValueError(f"No account called {uid}.")
    store.delete_docs(USERS, [user["id"]])
    if user["role"] in ("teacher", "owner"):
        changed = []
        for s in all_users(store).values():
            if user["id"] in s.get("teachers", []):
                s["teachers"] = [t for t in s["teachers"] if t != user["id"]]
                changed.append(s)
        if changed:
            store.put_docs(USERS, changed)


# ---------------------------------------------------------------- the demo student

def demo_settings(settings: dict) -> dict:
    return {"username": "demo", "coins": 300, "grade": 3, **settings.get("demo", {})}


def create_demo(store, password: str, settings: dict | None = None) -> dict:
    cfg = demo_settings(settings or load_settings())
    user = create(store, cfg["username"], "Demo", "student", password, demo=True)
    return reset_demo(store, user, settings)


def reset_demo(store, user: dict, settings: dict | None = None) -> dict:
    """Start the demo student fresh: no progress, the starting coins, and new words at about the demo's grade."""
    settings = settings or load_settings()
    cfg = demo_settings(settings)
    student = store.for_student(user["id"])
    student.load_dump({"words": {}})
    if cfg.get("grade") is not None:
        difficulty.save(student, difficulty.from_setup(store.all_words(), settings, grade=cfg["grade"]), settings)
    if cfg["coins"]:
        economy.award(student, "demo_start", cfg["coins"], "demo account")
    user = {**user, "reset_on": scheduler.today().isoformat()}
    store.put_docs(USERS, [user])
    return user


def reset_demo_if_new_day(store, user: dict) -> dict:
    """The demo starts fresh each day (on its first use), so visitors don't see each other's progress."""
    if user.get("demo") and user.get("reset_on") != scheduler.today().isoformat():
        return reset_demo(store, user)
    return user
