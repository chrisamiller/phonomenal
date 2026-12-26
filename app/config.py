import os
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = Path(os.environ.get("SPELLING_SETTINGS", ROOT / "settings.toml"))
DATA_DIR = Path(os.environ.get("SPELLING_DATA_DIR", ROOT / "data"))


def load_settings() -> dict:
    """Read settings fresh each time so edits apply without a restart."""
    with open(SETTINGS_PATH, "rb") as f:
        return tomllib.load(f)


def default_student(settings: dict | None = None) -> str:
    """The student id for the original single-user data: the sign-in name, lower-cased ("lexi").

    Used to move existing data under a student, and (until per-user sign-in) as the student for every request.
    """
    name = os.environ.get("SPELLING_USERNAME") or (settings or load_settings()).get("auth", {}).get("username", "")
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-") or "student"
