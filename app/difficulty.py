"""Each student's difficulty: a few simple controls a teacher can change, set up from a grade, plus recommendations.

The controls live in the student's own data (docs "profile", document "difficulty") and override settings.toml
for that student:
  level     [ranking] start_level: new words start here (easier ones are skipped); preview_max_level follows it
  size      [session] size: words in a spelling session
  new       [session] max_new_per_session (and max_new_per_day, which keeps its ratio to it)
  extras    [mission] min_extras = max_extras: activities picked alongside spelling
  custom    [ranking] priority_per_session: words from the student's own list (app/custom_words.py) per session
Anything not set uses settings.toml.

Recommendations look at first-try spelling answers over the last few practice days ([recommendations] in
settings.toml): missing too many suggests making it easier, getting nearly all right suggests harder.
"""
import copy
from collections import defaultdict

from . import scheduler

PROFILE, DOC = "profile", "difficulty"
CONTROLS = ("level", "size", "new", "extras", "custom")
MAX_CUSTOM = 5
SIZES = (5, 10, 15, 20, 25, 30)
MAX_NEW = 10
GRADES = {0: "K", 1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}


# ---------------------------------------------------------------- the controls

def get(store) -> dict:
    """This student's own controls (only the ones set)."""
    doc = store.get_doc(PROFILE, DOC) or {}
    return {k: doc[k] for k in CONTROLS if doc.get(k) is not None}


def defaults(settings: dict) -> dict:
    """The controls' values from settings.toml."""
    return {"level": settings["ranking"].get("start_level", 1), "size": settings["session"]["size"],
            "new": settings["session"]["max_new_per_session"], "extras": settings["mission"]["max_extras"],
            "custom": settings["ranking"].get("priority_per_session", 1)}


def current(store, settings: dict) -> dict:
    return {**defaults(settings), **get(store)}


def apply(settings: dict, controls: dict) -> dict:
    """settings.toml with a student's controls applied."""
    if not controls:
        return settings
    s = copy.deepcopy(settings)
    base = defaults(settings)
    if "level" in controls:
        r = s["ranking"]
        spread = r.get("preview_max_level", 0) - base["level"]   # how far the stretch words reach above it
        r["start_level"] = controls["level"]
        r["preview_max_level"] = min(r.get("levels", 10), controls["level"] + max(spread, 0))
    if "size" in controls:
        s["session"]["size"] = controls["size"]
    if "new" in controls:
        ratio = settings["session"]["max_new_per_day"] / max(1, base["new"])
        s["session"]["max_new_per_session"] = controls["new"]
        s["session"]["max_new_per_day"] = round(controls["new"] * ratio)
    if "extras" in controls:
        s["mission"]["min_extras"] = s["mission"]["max_extras"] = controls["extras"]
    if "custom" in controls:
        s["ranking"]["priority_per_session"] = controls["custom"]
    return s


def student_settings(store, settings: dict) -> dict:
    return apply(settings, get(store))


def check(changes: dict, settings: dict) -> dict:
    """Valid control values (raises ValueError). None means "back to settings.toml"."""
    out = {}
    for k, v in changes.items():
        if k not in CONTROLS:
            raise ValueError(f"unknown control: {k}")
        if v is None:
            out[k] = None
            continue
        if not isinstance(v, int) or isinstance(v, bool):
            raise ValueError(f"{k} must be a whole number")
        lo, hi = limits(settings)[k]
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi}")
        out[k] = v
    return out


def limits(settings: dict) -> dict:
    return {"level": (1, settings["ranking"].get("levels", 10)), "size": (SIZES[0], SIZES[-1]),
            "new": (0, MAX_NEW), "extras": (1, len(settings["mission"]["extras"])), "custom": (0, MAX_CUSTOM)}


def save(store, changes: dict, settings: dict) -> dict:
    changes = check(changes, settings)
    doc = {**(store.get_doc(PROFILE, DOC) or {}), **changes, "id": DOC}
    store.put_docs(PROFILE, [{k: v for k, v in doc.items() if v is not None}])
    return get(store)


# ---------------------------------------------------------------- grades and levels

def level_grades(words: dict, settings: dict) -> dict[int, float]:
    """Each level's average school grade, from the word lists its words come from ([ranking.tag_grades])."""
    tag_grades = settings["ranking"].get("tag_grades", {})
    grades = defaultdict(list)
    for w in words.values():
        level = (w.get("rank") or {}).get("level")
        g = [tag_grades[t] for t in w.get("tags", []) if t in tag_grades]
        if level and g:
            grades[level].append(min(g))
    return {lv: sum(g) / len(g) for lv, g in sorted(grades.items())}


def level_for_grade(words: dict, settings: dict, grade: int) -> int:
    """The level whose words are closest to this grade on average (the easier one on a tie). K is grade 0."""
    by_level = level_grades(words, settings)
    if not by_level:
        return settings["ranking"].get("start_level", 1)
    return min(by_level, key=lambda lv: (abs(by_level[lv] - grade), lv))


def level_labels(words: dict, settings: dict) -> dict[int, str]:
    """ "about 3rd grade" (or "about 1st–2nd grade" when it's in between) for each level."""
    name = lambda g: GRADES.get(g, f"{g}th")
    out = {}
    for lv, g in level_grades(words, settings).items():
        half = round(g * 2) / 2
        out[lv] = f"about {name(int(half))} grade" if half.is_integer() else f"about {name(int(half))}–{name(int(half) + 1)} grade"
    return out


def from_setup(words: dict, settings: dict, grade: int | None = None, size: int | None = None,
               extras: int | None = None) -> dict:
    """Controls from the new-student questions: grade, words a day, activities a day."""
    out = {}
    if grade is not None:
        if grade not in GRADES:
            raise ValueError("grade must be K (0) to 5")
        out["level"] = level_for_grade(words, settings, grade)
    if size is not None:
        out["size"] = size
        out["new"] = max(2, min(defaults(settings)["new"], size // 3))   # smaller sessions: fewer new words too
    if extras is not None:
        out["extras"] = extras
    return check(out, settings)


# ---------------------------------------------------------------- recommendations

def accuracy(store, settings: dict) -> dict:
    """First-try spelling answers over the last `window_days` practice days."""
    cfg = recommendation_settings(settings)
    meta = store.get_meta() or scheduler.new_meta()
    last_day = meta.get("practice_day", 0)
    first = {}
    for r in store.reviews():
        if "correct" not in r or r.get("spot_check") or r.get("day", 0) <= last_day - cfg["window_days"]:
            continue
        first.setdefault((r.get("day"), r["id"]), r["correct"])   # the first answer to each word each day
    answers = len(first)
    return {"answers": answers, "right": sum(first.values()),
            "share": sum(first.values()) / answers if answers else None, "window_days": cfg["window_days"]}


def recommendation_settings(settings: dict) -> dict:
    return {"window_days": 7, "min_answers": 30, "struggling_below": 0.7, "coasting_at": 0.95,
            **settings.get("recommendations", {})}


def recommend(store, settings: dict, words: dict | None = None) -> dict:
    """How the student is doing, and what to change about it (each suggestion can be applied as it is)."""
    cfg = recommendation_settings(settings)
    acc = accuracy(store, settings)
    now = current(store, settings)
    lim = limits(settings)
    labels = level_labels(words if words is not None else store.all_words(), settings)
    level_name = lambda lv: f"level {lv}" + (f" ({labels[lv]})" if lv in labels else "")
    out = {**acc, "state": "not_enough", "suggestions": []}
    if acc["answers"] < cfg["min_answers"]:
        out["message"] = (f"Not enough answers yet to judge ({acc['answers']} of {cfg['min_answers']} "
                          f"in the last {cfg['window_days']} practice days).")
        return out
    pct = round(acc["share"] * 100)
    tips = out["suggestions"]
    if acc["share"] < cfg["struggling_below"]:
        out["state"] = "struggling"
        out["message"] = f"Missing a lot: {pct}% right on the first try lately. Making it easier may help."
        if now["new"] > 1:
            n = max(1, now["new"] - 2)
            tips.append({"label": f"Fewer new words: {now['new']} → {n} a session",
                         "why": "More practice on words already started, fewer unfamiliar ones.", "change": {"new": n}})
        if now["size"] > lim["size"][0]:
            n = max(lim["size"][0], now["size"] - 5)
            tips.append({"label": f"Shorter sessions: {now['size']} → {n} words",
                         "why": "Less to get through each day.", "change": {"size": n}})
        if now["level"] > lim["level"][0]:
            n = now["level"] - 1
            tips.append({"label": f"Start new words lower: {level_name(now['level'])} → {level_name(n)}",
                         "why": "New words come from an easier level.", "change": {"level": n}})
    elif acc["share"] >= cfg["coasting_at"]:
        out["state"] = "coasting"
        out["message"] = f"Getting nearly everything right: {pct}% on the first try lately. Ready for more?"
        if now["new"] < lim["new"][1]:
            n = min(lim["new"][1], now["new"] + 2)
            tips.append({"label": f"More new words: {now['new']} → {n} a session",
                         "why": "Moves through the word list faster.", "change": {"new": n}})
        if now["level"] < lim["level"][1]:
            n = now["level"] + 1
            tips.append({"label": f"Start new words higher: {level_name(now['level'])} → {level_name(n)}",
                         "why": "New words come from a harder level.", "change": {"level": n}})
    else:
        out["state"] = "ok"
        out["message"] = f"Going well: {pct}% right on the first try lately. No changes needed."
    return out
