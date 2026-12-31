import asyncio
import re
import uuid
from contextvars import ContextVar
from datetime import datetime

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import achievements, aquarium, auth, chains, custom_words, difficulty, economy, match, missions, phonics, radar, scheduler, slicer, users, writing
from .config import DATA_DIR, ROOT, default_student, load_settings
from .grading import grade
from .store import MIGRATE, open_store

base_store = open_store()   # shared data (words, prompts, ranking, media) and every student's data
if base_store.needs_migration():
    raise SystemExit(MIGRATE)

# The student this request is for, set by the sign-in middleware: a student's own id, or for a teacher the
# student they're looking at. Outside a request (tests, scripts) it's the original student.
_OUTSIDE = object()
_student: ContextVar = ContextVar("student", default=_OUTSIDE)


def current_student() -> str:
    sid = _student.get()
    if sid is _OUTSIDE:
        return default_student()
    if sid is None:
        raise HTTPException(404, "No student chosen (add a student first).")
    return sid


class _CurrentStudentStore:
    """`store` below: the current request's student's view of base_store, so each feature sees only their data."""
    def __getattr__(self, name):
        return getattr(base_store.for_student(current_student()), name)


store = _CurrentStudentStore()
app = FastAPI(title="Phonomenal")
STATIC = ROOT / "static"


def _blank(sentence: str, word: str) -> str:
    return re.sub(rf"\b{re.escape(word)}\b", "_____", sentence, flags=re.IGNORECASE)


def _card(w: dict, kind: str) -> dict:
    return {
        "id": w["id"],
        "kind": kind,
        "audio_url": store.media_url(w["audio"]),
        "sentence_audio_url": store.media_url(w["sentence_audio"]),
        "sentence_blank": _blank(w["sentence"], w["word"]) if w["sentence"] else None,
        # Used only for the browser-voice fallback when a clip is missing.
        "speak_word": None if w["audio"] else w["word"],
        "speak_sentence": w["sentence"] if w["sentence"] and not w["sentence_audio"] else None,
    }


def _word(word_id: str) -> dict:
    w = store.get_word(word_id)
    if not w:
        raise HTTPException(404, "unknown word")
    return w


def _settings() -> dict:
    """settings.toml, with the current student's difficulty controls and own word list applied."""
    return custom_words.apply(difficulty.student_settings(store, load_settings()), store)


def _meta() -> dict:
    return store.get_meta() or scheduler.new_meta()


def _bump(counter: str, value: int | None = None) -> None:
    meta = _meta()
    c = meta.setdefault("counters", {})
    c[counter] = value if value is not None else c.get(counter, 0) + 1
    store.put_meta(meta)


def _with_achievements(awards: list[dict], settings: dict) -> list[dict]:
    return awards + achievements.check(store, settings)


def _bad(e: ValueError):
    raise HTTPException(400, str(e))


# ---------------------------------------------------------------- saved progress
# Each activity's in-progress state, so a reload carries on where the student left off. Kept for the day it
# was saved (in the student's time zone); after their midnight it's ignored and they start fresh.
SAVED = "saved_progress"
ACTIVITIES = ("spelling", "writing", "split", "match", "change", "slicer", "radar")
PAGES = ("/", "/progress", "/say")


def _saved(activity: str) -> dict | None:
    d = store.get_doc(SAVED, activity)
    state = d["state"] if d and d.get("state") and d.get("date") == scheduler.today().isoformat() else None
    # Word chains, slicer words or radar pairs edited since then: start fresh, as answers are checked against the current file.
    if state and activity == "change" and not chains.are_current(state.get("chains", [])):
        return None
    if state and activity == "slicer" and not slicer.are_current(state.get("items", [])):
        return None
    if state and activity == "radar" and not radar.are_current(state.get("items", [])):
        return None
    return state


def _clear_saved(activity: str) -> None:
    store.put_docs(SAVED, [{"id": activity, "date": None, "state": None}])


class Saved(BaseModel):
    state: dict | None


@app.get("/api/saved/{activity}")
def get_saved(activity: str):
    if activity not in ACTIVITIES:
        raise HTTPException(404, "unknown activity")
    return {"state": _saved(activity)}


@app.post("/api/saved/{activity}")
def put_saved(activity: str, s: Saved):
    if activity not in ACTIVITIES:
        raise HTTPException(404, "unknown activity")
    store.put_docs(SAVED, [{"id": activity, "date": scheduler.today().isoformat(), "state": s.state}])
    return {"ok": True}


# ---------------------------------------------------------------- home / mission

@app.get("/api/balance")
def balance():
    return {"balance": economy.balance(store)}


@app.get("/api/home")
def home():
    settings = _settings()
    m = missions.get_today(store)
    extras = settings["mission"]["extras"]
    return {
        "mission": m,
        "week": missions.week_summary(store, settings),
        "balance": economy.balance(store),
        "extras": extras,
        **missions.choices(store, settings),
        "min_extras": settings["mission"]["min_extras"],
        "max_extras": settings["mission"]["max_extras"],
        "new_items": aquarium.has_new_items(store),
        "has_prompts": writing.has_prompts(store),
        "repeat_credits": missions.repeat_credits_available(store, settings),
        "saved": {a: st.get("label") or "in progress" for a in ACTIVITIES if (st := _saved(a))},
    }


class Choose(BaseModel):
    extras: list[str]


@app.post("/api/mission/choose")
def mission_choose(c: Choose):
    try:
        return missions.choose(store, _settings(), c.extras)
    except ValueError as e:
        _bad(e)


class Done(BaseModel):
    activity: str


@app.post("/api/activity/done")
def activity_done(d: Done):
    """Spelling reports completion here; writing and splitting complete via their own endpoints."""
    if d.activity != "spelling":
        raise HTTPException(400, "only spelling completes this way")
    settings = _settings()
    _clear_saved("spelling")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "spelling"), settings)}


@app.get("/api/trophies")
def trophies():
    return achievements.shelf(store)


# ---------------------------------------------------------------- spelling

@app.get("/api/status")
def get_status():
    day = scheduler.current_day(_meta(), scheduler.today())
    progress = store.all_progress()
    counts = {"new": 0, "learning": 0, "due": 0, "mastered": 0}
    for wid in store.all_words():
        counts[scheduler.status(progress.get(wid), day)] += 1
    return counts


@app.post("/api/session")
def new_session():
    settings = _settings()
    meta = scheduler.advance_day(_meta(), scheduler.today(), settings)
    store.put_meta(meta)
    day = meta["practice_day"]
    returning = meta["return_day"] == day
    if returning:
        missions.mark_returning(store)
    words = store.all_words()
    picks = scheduler.build_session(words, store.all_progress(), settings, day, returning=returning)
    return {
        "cards": [_card(words[p["id"]], p["kind"]) for p in picks],
        "cover_and_write": settings["practice"]["cover_and_write"],
    }


class Answer(BaseModel):
    id: str
    typed: str
    practice: bool = False  # retries within a session and cover-and-write are not scored


class Rate(BaseModel):
    id: str
    typed: str
    choice: str


def _review(word_id: str, old: dict | None, p: dict, typed: str, correct: bool, rating: str, day: int) -> None:
    store.save_review(p, {"id": word_id, "ts": scheduler.utcnow().isoformat(), "day": day, "typed": typed,
                          "correct": correct, "rating": rating, "lapses_before": old["lapses"] if old else 0,
                          "spot_check": bool(old and old.get("retired"))})


@app.post("/api/answer")
def answer(a: Answer):
    settings = _settings()
    w = _word(a.id)
    result = grade(a.typed, w["word"], settings["grading"]["strict_case"])
    result["recorded"] = False
    if not result["correct"] and not a.practice:
        day = _meta()["practice_day"]
        old = store.get_progress(a.id)
        p, rating = scheduler.record(old, a.id, False, None, settings, day, scheduler.utcnow())
        _review(a.id, old, p, a.typed, False, rating, day)
        result["recorded"] = True
    return result


@app.post("/api/rate")
def rate(r: Rate):
    settings = _settings()
    w = _word(r.id)
    if not grade(r.typed, w["word"], settings["grading"]["strict_case"])["correct"]:
        raise HTTPException(400, "answer was not correct")
    if r.choice not in scheduler.CHOICES:
        raise HTTPException(400, f"choice must be one of {scheduler.CHOICES}")
    day = _meta()["practice_day"]
    old = store.get_progress(r.id)
    p, rating = scheduler.record(old, r.id, True, r.choice, settings, day, scheduler.utcnow())
    _review(r.id, old, p, r.typed, True, rating, day)
    mastered = p["retired"] and not (old and old.get("retired"))
    awards = []
    if old and old["lapses"] and not old.get("retired"):
        awards.append(economy.award(store, "rematch", settings["credits"]["rematch"], w["word"]))
    # /api/rate is only reached by a scored answer that was right first time (retries are practice).
    awards.append(economy.award(store, "correct_word", settings["credits"]["correct_word"], w["word"]))
    return {"due_in": scheduler.due_day(p) - day, "mastered": mastered,
            "awards": _with_achievements(awards, settings)}


# ---------------------------------------------------------------- writing

@app.get("/api/writing/today")
def writing_today():
    settings = _settings()
    p = writing.todays_prompt(store, settings)
    if not p:
        raise HTTPException(404, "no prompts loaded")
    done = writing.todays_response(store)
    return {"prompt": {"id": p["id"], "text": p["text"]}, "done": bool(done),
            "min_sentences": settings["writing"]["min_sentences"], "min_words": settings["writing"]["min_words"]}


class Writing(BaseModel):
    text: str
    started: str | None = None


@app.post("/api/writing/submit")
def writing_submit(wr: Writing):
    settings = _settings()
    p = writing.todays_prompt(store, settings)
    cfg = settings["writing"]
    text = wr.text.strip()
    if writing.count_sentences(text) < cfg["min_sentences"] and writing.count_words(text) < cfg["min_words"]:
        raise HTTPException(400, f"write at least {cfg['min_sentences']} sentences")
    rec = writing.submit(store, p, text, wr.started)
    _clear_saved("writing")
    awards = missions.complete_activity(store, settings, "writing")
    return {"words": rec["words"], "sentences": rec["sentences"], "awards": _with_achievements(awards, settings)}


@app.get("/api/export/writing")
def export_writing():
    return Response(writing.export_csv(store), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=writing-{current_student()}-{scheduler.today()}.csv"})


# ---------------------------------------------------------------- sound splitting

@app.post("/api/split/session")
def split_session():
    settings = _settings()
    words = phonics.pick_session(store, settings["split"]["words_per_session"])
    return {"session": uuid.uuid4().hex[:10], "words": words}


class SplitAnswer(BaseModel):
    session: str
    id: str
    count: int
    split: list[int]


@app.post("/api/split/answer")
def split_answer(a: SplitAnswer):
    w = _word(a.id)
    if (w.get("phonics") or {}).get("status") != "ok":
        raise HTTPException(400, "word not available for splitting")
    r = phonics.check(w, a.count, a.split)
    d = scheduler.today()
    store.append("split_results", [{
        "ts": scheduler.utcnow().isoformat(), "date": d.isoformat(), "session": a.session,
        "word_id": a.id, "word": w["word"], "count_answer": a.count, "count_ok": r["count_ok"],
        "split_answer": a.split, "split_ok": r["split_ok"], "graphemes": r["graphemes"],
        "vowel_team": r["vowel_team"],
    }])
    return r


@app.post("/api/split/finish")
def split_finish():
    settings = _settings()
    _clear_saved("split")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "split"), settings)}


# ---------------------------------------------------------------- sound match

@app.post("/api/match/session")
def match_session():
    cfg = _settings()["match"]
    sess = match.new_session(store, cfg["rounds_per_session"], cfg["cards_per_round"])
    return match.public(sess, lambda f: f"/phonics-sounds/{f}")


class MatchAnswer(BaseModel):
    session: str
    round: int
    selected: list[str]


@app.post("/api/match/answer")
def match_answer(a: MatchAnswer):
    try:
        return match.check(store, a.session, a.round, a.selected)
    except ValueError as e:
        _bad(e)


@app.post("/api/match/finish")
def match_finish():
    settings = _settings()
    _clear_saved("match")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "match"), settings)}


# ---------------------------------------------------------------- word chains

@app.post("/api/say/chain")
def say_chain():
    """For the grown-ups' "Say it out loud" page: not a mission activity, so it earns nothing."""
    return {"words": chains.new_session(store, "say", 1)["chains"][0]}


@app.post("/api/change/session")
def change_session():
    sess = chains.new_session(store, "change", _settings()["change"]["chains_per_session"])
    audio = {w["word"]: store.media_url(w["audio"]) for w in store.all_words().values() if w["audio"]}
    return {"session": sess["session"],
            "chains": [[{"word": w, "audio_url": audio.get(w)} for w in c] for c in sess["chains"]]}


class ChangeAnswer(BaseModel):
    session: str
    start: str
    target: str
    typed: str
    attempt: int


@app.post("/api/change/answer")
def change_answer(a: ChangeAnswer):
    try:
        return chains.check(store, a.session, a.start, a.target, a.typed, a.attempt)
    except ValueError as e:
        _bad(e)


@app.post("/api/change/finish")
def change_finish():
    settings = _settings()
    _clear_saved("change")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "change"), settings)}


# ---------------------------------------------------------------- word slicer

@app.post("/api/slicer/session")
def slicer_session():
    sess = slicer.new_session(store, _settings()["slicer"])
    clips = slicer.clips(store, sess["items"])
    return {"session": sess["session"],
            "items": [{**w, "audio_url": store.media_url(clips.get(w["word"]))} for w in sess["items"]],
            "prefixes": slicer.PREFIXES, "suffixes": slicer.SUFFIXES}


class SlicerSaid(BaseModel):
    session: str
    word: str
    got_it: bool
    attempt: int
    clean: bool | None = None     # taken apart with no wrong taps (the page checks the taps)


@app.post("/api/slicer/said")
def slicer_said(a: SlicerSaid):
    try:
        slicer.said(store, a.session, a.word, a.got_it, a.attempt, a.clean)
    except ValueError as e:
        _bad(e)
    return {"ok": True}


@app.post("/api/slicer/finish")
def slicer_finish():
    settings = _settings()
    _clear_saved("slicer")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "slicer"), settings)}


# ---------------------------------------------------------------- word radar

@app.post("/api/radar/session")
def radar_session():
    return radar.new_session(store, _settings())


class RadarAnswer(BaseModel):
    session: str
    freq: str
    word: str
    right: bool


@app.post("/api/radar/answer")
def radar_answer(a: RadarAnswer):
    try:
        radar.record(store, a.session, a.freq, a.word, a.right)
    except ValueError as e:
        _bad(e)
    return {"ok": True}


@app.post("/api/radar/finish")
def radar_finish():
    settings = _settings()
    _clear_saved("radar")
    return {"awards": _with_achievements(missions.complete_activity(store, settings, "radar"), settings),
            "tiers": radar.tiers(store.records(radar.RESULTS), settings)}


# ---------------------------------------------------------------- aquarium

@app.get("/api/aquarium")
def aquarium_view():
    aquarium.mark_seen(store)
    return aquarium.view(store)


class Buy(BaseModel):
    item: str


@app.post("/api/aquarium/buy")
def aquarium_buy(b: Buy):
    try:
        aquarium.buy(store, b.item)
    except ValueError as e:
        _bad(e)
    return {**aquarium.view(store), "awards": achievements.check(store, _settings())}


class Layout(BaseModel):
    positions: dict[str, dict]


@app.post("/api/aquarium/layout")
def aquarium_layout(l: Layout):
    if aquarium.save_layout(store, l.positions):
        _bump("rearrangements")
    return {"awards": achievements.check(store, _settings())}


class Use(BaseModel):
    slot: str              # background, sand or effect
    item: str | None = None
    on: bool = True        # effects only: switch it on or off


@app.post("/api/aquarium/use")
def aquarium_use(u: Use):
    if u.slot not in (*aquarium.SLOTS, "effect"):
        raise HTTPException(400, "bad slot")
    try:
        aquarium.use_upgrade(store, u.item, u.slot, u.on)
    except ValueError as e:
        _bad(e)
    return aquarium.view(store)


@app.get("/api/aquarium/bottle")
def aquarium_bottle():
    return {"message": aquarium.bottle_message()}


class ItemRef(BaseModel):
    uid: str


@app.post("/api/aquarium/stash")
def aquarium_stash(i: ItemRef):
    try:
        aquarium.stash(store, i.uid)
    except ValueError as e:
        _bad(e)
    return aquarium.view(store)


@app.post("/api/aquarium/place")
def aquarium_place(i: ItemRef):
    try:
        if aquarium.place(store, i.uid)["swapped"]:
            _bump("tank_swaps")
    except ValueError as e:
        _bad(e)
    return {**aquarium.view(store), "awards": achievements.check(store, _settings())}


class Archive(BaseModel):
    name: str | None = None


@app.post("/api/aquarium/archive")
def aquarium_archive(a: Archive):
    try:
        aquarium.archive(store, a.name)
    except ValueError as e:
        _bad(e)
    return {**aquarium.view(store), "awards": achievements.check(store, _settings())}


@app.post("/api/fish-whisperer")
def fish_whisperer():
    _bump("fish_whisperer", 1)
    _bump("fish_whisperer_day", scheduler.today().isoformat())   # it can be earned once a day
    return {"awards": achievements.check(store, _settings())}


# ---------------------------------------------------------------- grown-ups

@app.get("/api/progress")
def progress_report():
    meta = _meta()
    day = scheduler.current_day(meta, scheduler.today())
    progress = store.all_progress()
    reviews = store.reviews()
    words = store.all_words()
    rows = []
    for w in words.values():
        p = progress.get(w["id"])
        rows.append({
            "word": w["word"], "tags": w["tags"], "status": scheduler.status(p, day),
            "reps": p["reps"] if p else 0, "lapses": p["lapses"] if p else 0,
            "streak": p["streak"] if p else 0,
            "difficulty": round(p["card"]["difficulty"], 1) if p else None,
            "due_in": scheduler.due_day(p) - day if p and not p["retired"] else None,
            "last_review": p["last_review"] if p else None,
            "level": (w.get("rank") or {}).get("level"),
        })
    recent = [{**r, "word": words[r["id"]]["word"] if r["id"] in words else r["id"]} for r in reviews[-50:][::-1]]
    return {"words": rows, "recent": recent, "practice_day": meta["practice_day"],
            "last_practice_date": meta["last_practice_date"], "slicer": slicer.report(store),
            "radar": radar.report(store, _settings()), **_levels_report(words, progress, day)}


def _levels_report(words: dict, progress: dict, day: int) -> dict:
    settings = _settings()
    if settings["ranking"]["mode"] != "level":
        return {"ranking": None}
    info = scheduler.pace(words, progress, settings, day)
    levels = {}
    for wid, w in words.items():
        lv = (w.get("rank") or {}).get("level")
        if lv:
            row = levels.setdefault(lv, {"level": lv, "words": 0, "introduced": 0, "mastered": 0,
                                         "skipped": lv < settings["ranking"].get("start_level", 1)})
            row["words"] += 1
            row["introduced"] += wid in progress
            row["mastered"] += bool(progress.get(wid, {}).get("retired"))
    new = [wid for wid in words if wid not in progress]
    upcoming = scheduler.new_queue(new, words, progress, settings, day, info)[:20]
    return {"ranking": {"pace": info, "levels": [levels[k] for k in sorted(levels)],
                        "unranked": sum(1 for w in words.values() if "order" not in (w.get("rank") or {})),
                        "upcoming": [{"word": words[w]["word"], "level": (words[w].get("rank") or {}).get("level")}
                                     for w in upcoming]}}


@app.get("/api/backup")
def backup():
    """This student's data (and the shared word list) as one JSON file; restore with `restore-backup --student`."""
    import json
    name = f"spelling-backup-{current_student()}-{scheduler.today().isoformat()}.json"
    return Response(json.dumps(store.dump(), ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@app.get("/api/economy")
def economy_report():
    view = aquarium.view(store)
    prices = {i["id"]: i["price"] for i in view["shop"]}
    owned = {i["id"] for i in view["shop"] if i["owned"]}
    earned = sorted(store.docs(achievements.EARNED).values(), key=lambda a: a["ts"], reverse=True)
    return {**economy.report(store, prices, owned), "achievements": earned,
            "missions": missions.completed(store)[-30:]}


# ---------------------------------------------------------------- accounts

def _me(request: Request) -> dict:
    return request.state.user


def _owner(request: Request) -> dict:
    user = _me(request)
    if not users.is_owner(user):
        raise HTTPException(403, "Only the owner can do that.")
    return user


def _need_accounts() -> None:
    if not users.any_accounts(base_store):
        raise HTTPException(400, "Create the owner account first: python -m app.cli user add NAME --role owner")


@app.get("/api/me")
def me(request: Request):
    user = _me(request)
    sid = _student.get()
    return {"user": users.public(user), "is_teacher": users.is_teacher(user), "is_owner": users.is_owner(user),
            "accounts": users.any_accounts(base_store),
            "students": [users.public(s) for s in users.students_for(base_store, user)],
            "student": sid if isinstance(sid, str) else None,
            # The time zone the student's days follow, and where it comes from (student, teacher <id>, default).
            "timezone": dict(zip(("tz", "source"), users.timezone_for(base_store, sid if isinstance(sid, str) else None))),
            "default_timezone": scheduler.default_timezone()}


class Setup(BaseModel):
    """The new-student questions."""
    grade: int | None = None     # 0 (K) to 5
    size: int | None = None      # words a day
    extras: int | None = None    # activities a day besides spelling
    tz: str | None = None        # their time zone (empty: their teacher's, or the default)


class NewAccount(BaseModel):
    name: str
    username: str
    password: str
    teacher: str | None = None   # the owner can put a new student with a teacher
    setup: Setup | None = None


@app.post("/api/admin/students")
def add_student(a: NewAccount, request: Request):
    """A teacher adds a student of their own (the owner: for any teacher, or none)."""
    user = _me(request)
    _need_accounts()
    if users.is_owner(user):
        teachers = [a.teacher] if a.teacher else []
    else:
        teachers = [user["id"]]
    for t in teachers:
        if not ((t2 := users.get(base_store, t)) and t2["role"] in ("teacher", "owner")):
            raise HTTPException(400, f"No teacher called {t}.")
    settings, setup = load_settings(), a.setup or Setup()
    try:
        controls = difficulty.from_setup(base_store.all_words(), settings, setup.grade, setup.size, setup.extras)
        if setup.tz:
            scheduler.check_timezone(setup.tz)
        s = users.create(base_store, a.username, a.name, "student", a.password, teachers=teachers)
    except ValueError as e:
        _bad(e)
    if setup.tz:
        s = users.set_timezone(base_store, s["id"], setup.tz)
    if controls:
        difficulty.save(base_store.for_student(s["id"]), controls, settings)
    return {"student": users.public(s)}


@app.post("/api/admin/teachers")
def add_teacher(a: NewAccount, request: Request):
    _owner(request)
    _need_accounts()
    try:
        t = users.create(base_store, a.username, a.name, "teacher", a.password)
    except ValueError as e:
        _bad(e)
    return {"teacher": users.public(t)}


class NewPassword(BaseModel):
    username: str
    password: str


@app.post("/api/admin/password")
def change_password(n: NewPassword, request: Request):
    """Your own password, one of your students', or (the owner) anyone's."""
    user = _me(request)
    _need_accounts()
    target = users.get(base_store, n.username)
    allowed = target and (users.is_owner(user) or target["id"] == user["id"]
                          or (target["role"] == "student" and users.can_see(base_store, user, target["id"])))
    if not allowed:
        raise HTTPException(403, "You can change your own password and your students' passwords.")
    try:
        changed = users.set_password(base_store, target["id"], n.password)
    except ValueError as e:
        _bad(e)
    resp = JSONResponse({"ok": True})
    if changed["id"] == user["id"]:   # other devices are signed out, but not this one
        _set_cookie(resp, request, changed)
    return resp


class TimeZone(BaseModel):
    username: str
    tz: str | None = None   # empty: back to the usual one (their teacher's, or the default)


@app.post("/api/admin/timezone")
def set_timezone(z: TimeZone, request: Request):
    """Your own time zone (for teachers: the default for your students), a student's, or (the owner) anyone's."""
    user = _me(request)
    _need_accounts()
    target = users.get(base_store, z.username)
    allowed = target and (users.is_owner(user) or target["id"] == user["id"]
                          or (target["role"] == "student" and users.can_see(base_store, user, target["id"])))
    if not allowed:
        raise HTTPException(403, "You can change your own time zone and your students'.")
    try:
        changed = users.set_timezone(base_store, target["id"], z.tz)
    except ValueError as e:
        _bad(e)
    return {"user": users.public(changed)}


@app.get("/api/admin/difficulty")
def get_difficulty():
    """The student's difficulty controls (with what they'd be by default), and recommendations."""
    settings, words = load_settings(), store.all_words()
    labels = difficulty.level_labels(words, settings)
    lim = difficulty.limits(settings)
    return {"controls": difficulty.current(store, settings), "own": difficulty.get(store),
            "defaults": difficulty.defaults(settings),
            "limits": {k: list(v) for k, v in lim.items()}, "sizes": list(difficulty.SIZES),
            "levels": [{"level": lv, "label": labels.get(lv, "")} for lv in range(lim["level"][0], lim["level"][1] + 1)],
            "grades": [{"grade": g, "name": n, "level": difficulty.level_for_grade(words, settings, g)}
                       for g, n in difficulty.GRADES.items()],
            "recommendations": difficulty.recommend(store, _settings(), words)}


class Controls(BaseModel):
    changes: dict


@app.post("/api/admin/difficulty")
def set_difficulty(c: Controls):
    """Change the student's controls (a value of null: back to settings.toml)."""
    try:
        difficulty.save(store, c.changes, load_settings())
    except ValueError as e:
        _bad(e)
    return get_difficulty()


@app.get("/api/admin/custom-words")
def get_custom_words():
    """The student's own word list, with how each word is going."""
    return {"words": custom_words.listing(store), "per_session": difficulty.current(store, load_settings())["custom"],
            "max_per_session": difficulty.MAX_CUSTOM}


class Paste(BaseModel):
    text: str


@app.post("/api/admin/custom-words")
def add_custom_words(p: Paste, request: Request):
    """Add a pasted list of words (one per line, optionally "word, sentence") to the student's list."""
    try:
        report = custom_words.add(store, p.text, load_settings(), by=_me(request)["id"])
    except ValueError as e:
        _bad(e)
    return {**report, **get_custom_words()}


class WordIds(BaseModel):
    ids: list[str]


@app.post("/api/admin/custom-words/remove")
def remove_custom_words(w: WordIds):
    custom_words.remove(store, w.ids)
    return get_custom_words()


@app.get("/api/admin/users")
def list_users(request: Request):
    _owner(request)
    return {"users": sorted((users.public(u) for u in users.all_users(base_store).values()),
                            key=lambda u: (-users.ROLES.index(u["role"]), u["name"].lower()))}


class Assign(BaseModel):
    student: str
    teacher: str
    add: bool = True


@app.post("/api/admin/assign")
def assign_student(a: Assign, request: Request):
    _owner(request)
    try:
        return {"student": users.public(users.assign(base_store, a.student, a.teacher, a.add))}
    except ValueError as e:
        _bad(e)


@app.post("/api/admin/demo/reset")
def reset_demo(request: Request):
    _owner(request)
    demo = next((u for u in users.all_users(base_store).values() if u.get("demo")), None)
    if not demo:
        raise HTTPException(404, "There's no demo account (python -m app.cli user demo).")
    users.reset_demo(base_store, demo)
    return {"ok": True}


app.mount("/media", StaticFiles(directory=base_store.media_dir), name="media")
# check_dir=False: the clips aren't in git, so a fresh checkout can still start (sound match just stays silent).
app.mount("/phonics-sounds", StaticFiles(directory=match.CLIPS_DIR, check_dir=False), name="phonics-sounds")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def revalidate_app_files(request, call_next):
    # Browsers otherwise keep using old copies of the JS/CSS modules after an update, and a mix of
    # old and new modules breaks the page. "no-cache" still uses the cached copy when it's unchanged.
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") or path in PAGES:
        response.headers["Cache-Control"] = "no-cache"
    return response


# Who can load what. Students use the practice pages; teachers (and the owner) use the grown-ups' pages,
# choosing a student with ?student=<id>. The original single sign-in (no accounts yet) can use both.
TEACHER_PATHS = ("/progress", "/say", "/api/progress", "/api/economy", "/api/backup", "/api/export/writing",
                 "/api/say/chain")
ANYONE_PATHS = ("/logout", "/api/me")


def _area(path: str) -> str:
    if path in TEACHER_PATHS or path.startswith("/api/admin/"):
        return "teacher"
    if path in ANYONE_PATHS or path.startswith(("/media/", "/phonics-sounds/")):
        return "anyone"
    return "student"


def _signed_in_user(request: Request, settings: dict) -> dict | None:
    if not auth.enabled():
        return users.legacy_user(settings)
    return auth.user_from_cookie(base_store, settings, request.cookies.get(auth.COOKIE))


def _student_for(user: dict, area: str, asked: str | None) -> str | None:
    if area == "student" or (users.is_student(user) and not asked):
        return user["id"]
    visible = users.students_for(base_store, user)
    if asked:
        if not any(s["id"] == asked for s in visible):
            raise HTTPException(403, "That student isn't one of yours.")
        return asked
    return visible[0]["id"] if visible else None


def _timezone(sid: str | None, settings: dict) -> str | None:
    return users.timezone_for(base_store, sid, settings)[0] if users.any_accounts(base_store) else None


def _not_here(path: str, home: str):
    if path.startswith("/api/"):
        return JSONResponse({"detail": "This account can't use that."}, status_code=403)
    return RedirectResponse(home, status_code=303)


@app.middleware("http")
async def require_sign_in(request, call_next):
    path = request.url.path
    if auth.is_open(path):
        return await call_next(request)
    settings = load_settings()
    user = await run_in_threadpool(_signed_in_user, request, settings)
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Please sign in"}, status_code=401)
        if path in PAGES:
            return RedirectResponse(f"/login?next={path}", status_code=303)
        return Response(status_code=401)
    area = _area(path)
    if area == "teacher" and not users.is_teacher(user):
        return _not_here(path, "/")
    if area == "student" and not users.is_student(user):
        return _not_here(path, "/progress")
    try:
        sid = await run_in_threadpool(_student_for, user, area, request.query_params.get("student"))
    except HTTPException as e:
        return JSONResponse({"detail": e.detail}, status_code=e.status_code)
    # "Today" follows the student's time zone (for a teacher, the student they're looking at).
    tz = await run_in_threadpool(_timezone, sid, settings)
    tz_token, token = scheduler.use_timezone(tz), _student.set(sid)
    try:
        if user.get("demo"):
            user = await run_in_threadpool(users.reset_demo_if_new_day, base_store, user)
        request.state.user = user
        return await call_next(request)
    finally:
        _student.reset(token)
        scheduler.reset_timezone(tz_token)


class Login(BaseModel):
    username: str
    password: str


# Sign-ins wait here for their turn, rather than in the threads that serve everyone else's requests.
_login_slots = anyio.CapacityLimiter(users.MAX_CHECKS)


@app.post("/api/login")
async def login(body: Login, request: Request):
    if not auth.start_attempt(body.username):
        raise HTTPException(429, "Too many tries. Wait 15 minutes, then try again.")
    user = await anyio.to_thread.run_sync(auth.login, base_store, load_settings(), body.username, body.password,
                                          limiter=_login_slots)
    if not user:
        await asyncio.sleep(1)   # slows down guessing
        raise HTTPException(401, "That name or password isn't right. Try again!")
    auth.clear_attempts(body.username)
    resp = JSONResponse({"ok": True, "home": "/" if users.is_student(user) else "/progress"})
    _set_cookie(resp, request, user)
    return resp


def _set_cookie(resp: Response, request: Request, user: dict) -> None:
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(auth.COOKIE, auth.make_cookie(user), max_age=auth.MAX_AGE,
                    httponly=True, samesite="lax", secure=https)


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/progress")
def progress_page():
    return FileResponse(STATIC / "progress.html")


@app.get("/say")
def say_page():
    return FileResponse(STATIC / "say.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")
