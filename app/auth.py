"""Sign-in: accounts from app/users.py, and a signed cookie that lasts a year so a student stays signed in.

The cookie is "user|session version|issued|signature", signed with SPELLING_SECRET_KEY or a random key saved
in the data folder. Changing a password bumps the session version, which signs out every device.

Until the first account is created, the original single sign-in still works: the name from [auth] in
settings.toml (or SPELLING_USERNAME) and SPELLING_PASSWORD, with its old cookie ("user|issued|signature").
SPELLING_AUTH=off turns sign-in off (the tests use this): everyone is that original user.
"""
import hashlib
import hmac
import os
import secrets
import time

from . import users
from .config import DATA_DIR

COOKIE = "spelling_session"
MAX_AGE = 365 * 24 * 3600
# Paths anyone can load: the sign-in page itself and the app's code/styles/icons.
OPEN = ("/login", "/api/login", "/static/", "/manifest.webmanifest", "/favicon.ico")


def enabled() -> bool:
    return os.environ.get("SPELLING_AUTH", "on").lower() != "off"


def credentials(settings: dict) -> tuple[str, str]:
    """The original single sign-in (used only while there are no accounts)."""
    cfg = settings.get("auth", {})
    return (os.environ.get("SPELLING_USERNAME", cfg.get("username", "")),
            os.environ.get("SPELLING_PASSWORD", cfg.get("password", "")))


def _secret() -> bytes:
    if key := os.environ.get("SPELLING_SECRET_KEY"):
        return key.encode()
    path = DATA_DIR / "secret_key"
    if not path.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def _sign(payload: str) -> str:
    return hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()


def _legacy_login(settings: dict, username: str, password: str) -> bool:
    user, pw = credentials(settings)
    # Username ignores case ("lexi" works); the password must match exactly.
    return bool(user and pw) and hmac.compare_digest(username.strip().lower(), user.lower()) \
        and hmac.compare_digest(password, pw)


def login(store, settings: dict, username: str, password: str) -> dict | None:
    """The account for this name and password, or None."""
    if not users.any_accounts(store):
        return users.legacy_user(settings) if _legacy_login(settings, username, password) else None
    user = users.get(store, username)
    # Check a password even for an unknown name, so the answer takes the same time either way.
    ok = users.check_password(user["password"] if user else users.DUMMY_HASH, password)
    return user if user and ok else None


# Recent sign-in attempts per name: {name: [times]}. In memory, which is enough with one server instance.
MAX_ATTEMPTS = 10
ATTEMPT_WINDOW = 15 * 60
MAX_NAMES = 20000
_attempts: dict[str, list[float]] = {}


def _attempt_key(username: str) -> str:
    return username.strip().lower()[:40]   # real names are up to 30 characters


def start_attempt(username: str) -> bool:
    """Count a sign-in attempt; False if this name has had too many. Unknown names count just the same.

    Counted before the password is checked, so attempts sent all at once can't slip past the limit.
    """
    now, key = time.monotonic(), _attempt_key(username)
    recent = [t for t in _attempts.pop(key, []) if now - t < ATTEMPT_WINDOW]
    ok = len(recent) < MAX_ATTEMPTS
    _attempts[key] = recent + [now] if ok else recent   # (re-added last: the dict stays in order of use)
    while len(_attempts) > MAX_NAMES:
        del _attempts[next(iter(_attempts))]
    return ok


def clear_attempts(username: str) -> None:
    _attempts.pop(_attempt_key(username), None)


def make_cookie(user: dict) -> str:
    if user["role"] == users.LEGACY:
        payload = f"{user['id']}|{int(time.time())}"
    else:
        payload = f"{user['id']}|{user.get('sv', 0)}|{int(time.time())}"
    return f"{payload}|{_sign(payload)}"


def user_from_cookie(store, settings: dict, value: str | None) -> dict | None:
    """The signed-in account, or None (no cookie, a forged or expired one, or a changed password)."""
    parts = (value or "").split("|")
    if len(parts) not in (3, 4) or not hmac.compare_digest(parts[-1], _sign("|".join(parts[:-1]))):
        return None
    try:
        issued = int(parts[-2])
    except ValueError:
        return None
    if time.time() - issued >= MAX_AGE:
        return None
    if len(parts) == 3:   # the original single sign-in: only while there are no accounts
        if users.any_accounts(store) or parts[0] != credentials(settings)[0].lower():
            return None
        return users.legacy_user(settings)
    user = users.get(store, parts[0])
    if not user or str(user.get("sv", 0)) != parts[1]:
        return None
    return user


def is_open(path: str) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in OPEN)
