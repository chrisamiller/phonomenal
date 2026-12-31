import importlib
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import phonics

REAL_CMUDICT = Path(__file__).resolve().parent.parent / "data" / "phonics" / "cmudict.dict"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SPELLING_DATA_DIR", str(tmp_path))
    import app.config
    importlib.reload(app.config)
    main = importlib.reload(importlib.import_module("app.main"))
    main.store.put_words([
        {"id": w, "word": w, "sentence": f"I see a {w}.", "audio": None, "sentence_audio": None,
         "tags": ["t"], "added": str(i), "phonics": phonics.analyse(w)}
        for i, w in enumerate(["cat", "ship", "rain", "box", "night", "stop"])
    ])
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("# Opinions\nWhat is the best season?\n# Quick questions\nWhat makes you laugh?\n")
    main.writing.import_prompts(main.store, prompts)
    return TestClient(main.app), main


def credits(main):
    return main.economy.balance(main.store)


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_alignment_conventions():
    def split(w):
        return "|".join(phonics.analyse(w).get("graphemes", [])) or phonics.analyse(w)["reason"]
    assert split("prowl") == "p|r|ow|l"
    assert split("box") == "b|o|x"          # x is one sound
    assert split("quit") == "qu|i|t"        # qu is one sound
    assert split("ball") == "b|a|ll"        # double letters are one sound
    assert split("stop") == "s|t|o|p"       # blends stay separate
    assert split("knee") == "kn|ee"
    assert split("warm") == "w|ar|m"
    assert split("cake") == "silent e"      # silent-e words are left out
    assert split("smiled") == "silent e"
    assert split("rolled") == "r|o|ll|ed"
    assert split("think") == "th|i|nk"     # nk is one unit (UFLI)
    assert split("bank") == "b|a|nk"


def test_mission_flow_and_credits(client):
    c, main = client
    home = c.get("/api/home").json()
    assert home["mission"]["chosen"] is None and home["balance"] == 0 and home["has_prompts"]
    assert c.post("/api/mission/choose", json={"extras": ["writing"]}).status_code == 400
    assert c.post("/api/mission/choose", json={"extras": ["writing", "split"]}).json()["chosen"] == ["spelling", "writing", "split"]

    awards = c.post("/api/activity/done", json={"activity": "spelling"}).json()["awards"]
    assert [a["source"] for a in awards if a["kind"] == "credits"] == ["activity"]
    # Doing it again the same day earns the smaller bonus-practice amount.
    again = c.post("/api/activity/done", json={"activity": "spelling"}).json()["awards"]
    assert [a["source"] for a in again] == ["activity_repeat"]

    c.post("/api/split/finish")
    today = c.get("/api/writing/today").json()
    assert today["prompt"]["text"] in ("What is the best season?", "What makes you laugh?")
    assert c.post("/api/writing/submit", json={"text": "Too short."}).status_code == 400
    text = "I like summer. It is warm and sunny. We swim every day."
    r = c.post("/api/writing/submit", json={"text": text}).json()
    assert r["sentences"] == 3
    kinds = {(a["kind"], a.get("source") or a.get("id")) for a in r["awards"]}
    assert ("credits", "mission") in kinds
    assert ("achievement", "mission-milestones@1") in kinds and ("achievement", "storyteller@1") in kinds
    # activity 20 + repeat 10 + 2 activities 40 + mission 40 + Mission Milestones 14 + Storyteller 16,
    # plus Early Bird / Night Owl / Weekend Warrior, depending on when the test runs
    clock = sum(a["credits"] for a in r["awards"] if a.get("achievement") in ("early-bird", "night-owl", "weekend-warrior"))
    assert credits(main) == 140 + clock
    assert c.get("/api/writing/today").json()["done"]
    csv = c.get("/api/export/writing").text
    assert "We swim every day." in csv

    week = c.get("/api/home").json()["week"]
    assert week["count"] == 1 and week["goal"] == 5


def test_split_game(client):
    c, main = client
    s = c.post("/api/split/session").json()
    ids = {w["id"] for w in s["words"]}
    assert ids <= {"cat", "ship", "rain", "box", "night", "stop"}
    r = c.post("/api/split/answer", json={"session": s["session"], "id": "ship", "count": 3, "split": [2, 3]}).json()
    assert r["count_ok"] and r["split_ok"] and r["graphemes"] == ["sh", "i", "p"]
    r = c.post("/api/split/answer", json={"session": s["session"], "id": "rain", "count": 4, "split": [1, 2, 3]}).json()
    assert not r["count_ok"] and not r["split_ok"] and r["boundaries"] == [1, 3] and r["vowel_team"]
    awards = c.post("/api/split/finish").json()["awards"]
    assert any(a.get("detail") == "split" for a in awards)


def test_aquarium_and_economy(client):
    c, main = client
    assert c.post("/api/aquarium/buy", json={"item": "guppy"}).status_code == 400  # no credits yet
    main.economy.award(main.store, "test", 100)
    view = c.post("/api/aquarium/buy", json={"item": "guppy"}).json()
    assert credits(main) == 60 + 6  # 100 - 40, plus First Fish achievement
    assert any(a.get("id") == "first-fish" for a in view["awards"])
    uid = view["project"]["items"][0]["uid"]
    c.post("/api/aquarium/layout", json={"positions": {uid: {"x": 50, "y": 30}}})
    assert main.store.get_meta()["counters"]["rearrangements"] == 1

    main.economy.award(main.store, "test", 100)
    c.post("/api/aquarium/buy", json={"item": "bg-reef"})
    assert c.get("/api/aquarium").json()["project"]["tank"]["background"] == "bg-reef"
    assert c.post("/api/aquarium/use", json={"slot": "background", "item": "bg-deep"}).status_code == 400

    view = c.post("/api/aquarium/archive", json={"name": "My first tank"}).json()
    assert view["project"]["items"] == [] and view["gallery"][0]["name"] == "My first tank"
    assert any(a.get("id") == "fresh-start@1" for a in view["awards"])

    eco = c.get("/api/economy").json()
    assert eco["spent_total"] == 140 and eco["purchases"][0]["item"] == "guppy"
    priciest = max((i for i in main.aquarium.catalog().values() if main.aquarium.on_sale(i)), key=lambda i: i["price"])
    assert eco["most_expensive_unowned"]["item"] == priciest["id"]


def test_inventory_take_out_and_put_back(client):
    c, main = client
    main.economy.award(main.store, "test", 500)
    for item in ("guppy", "treasure-chest"):
        assert c.post("/api/aquarium/buy", json={"item": item}).status_code == 200
    view = c.get("/api/aquarium").json()
    fish = next(i for i in view["project"]["items"] if i["item"] == "guppy")

    view = c.post("/api/aquarium/stash", json={"uid": fish["uid"]}).json()
    assert [i["item"] for i in view["project"]["items"]] == ["treasure-chest"]
    assert [(i["uid"], i["item"]) for i in view["inventory"]] == [(fish["uid"], "guppy")]
    assert next(i for i in view["shop"] if i["id"] == "guppy")["owned"] == 1   # still hers
    assert c.post("/api/aquarium/stash", json={"uid": fish["uid"]}).status_code == 400

    # The inventory stays with her when she starts a new tank.
    c.post("/api/aquarium/archive", json={"name": "First"})
    view = c.post("/api/aquarium/place", json={"uid": fish["uid"]}).json()
    assert view["inventory"] == [] and view["project"]["items"][0]["uid"] == fish["uid"]
    assert c.post("/api/aquarium/place", json={"uid": fish["uid"]}).status_code == 400

    # Can't put something back into a full tank.
    c.post("/api/aquarium/stash", json={"uid": fish["uid"]})
    main.store.put_docs(main.aquarium.PROJECTS, [{**main.aquarium.active(main.store),
        "items": [{"uid": f"u{n}", "item": "guppy", "x": 10, "y": 20} for n in range(main.aquarium.capacity(main.store))]}])
    assert c.post("/api/aquarium/place", json={"uid": fish["uid"]}).status_code == 400


def test_rematch_awards_credits(client):
    c, main = client
    c.post("/api/session")
    c.post("/api/answer", json={"id": "cat", "typed": "kat"})       # a miss
    r = c.post("/api/rate", json={"id": "cat", "typed": "cat", "choice": "easy"}).json()
    assert any(a.get("source") == "rematch" for a in r["awards"])


def test_trophy_shelf_hides_hidden(client):
    c, _ = client
    shelf = c.get("/api/trophies").json()
    assert shelf["items"] == [] and shelf["unearned"] == len(main_achievements())
    c.post("/api/mission/choose", json={"extras": ["split", "match"]})
    c.post("/api/activity/done", json={"activity": "spelling"})
    c.post("/api/split/finish")
    c.post("/api/match/finish")
    shelf = c.get("/api/trophies").json()
    assert "mission-milestones" in {i["id"] for i in shelf["items"]}
    assert all(i["today"] for i in shelf["items"])


def main_achievements():
    from app import achievements
    return achievements.load()


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_sound_match(client):
    c, main = client
    extra = ["cow", "out", "now", "town", "snow", "boat", "cat", "pig", "sun", "bed", "hot", "dog",
             "shout", "loud", "grow", "fish", "book", "moon", "red", "map"]
    main.store.put_words([{"id": w, "word": w, "sentence": "", "audio": None, "sentence_audio": None,
                           "tags": ["t"], "added": "9", "phonics": phonics.analyse(w)} for w in extra])
    sess = main.match.new_session(main.store, 1, 8)
    rnd = sess["rounds"][0]
    pub = c.post("/api/match/session").json()
    assert "positives" not in pub["rounds"][0] and pub["rounds"][0]["audio_url"].startswith("/phonics-sounds/")
    # Answer the stored round perfectly, then badly.
    r = c.post("/api/match/answer", json={"session": sess["id"], "round": 0, "selected": rnd["positives"]}).json()
    assert r["correct"] and all(v in ("hit", "ok") for v in r["verdicts"].values())
    r = c.post("/api/match/answer", json={"session": sess["id"], "round": 0, "selected": []}).json()
    assert not r["correct"] and "missed" in r["verdicts"].values()
    # Checking an empty round doesn't count toward the lookalike achievement.
    before = main.match.stats(main.store)["lookalikes_rejected"]
    for _ in range(3):
        c.post("/api/match/answer", json={"session": sess["id"], "round": 0, "selected": []})
    assert main.match.stats(main.store)["lookalikes_rejected"] == before
    assert any(a.get("detail") == "match" for a in c.post("/api/match/finish").json()["awards"])


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_sound_mapping_follows_spelling():
    from app import match
    def sounds(w):
        a = phonics.analyse(w)
        return [match.sound_of(g, tuple(p)) for g, p in zip(a["graphemes"], a["phonemes"])]
    assert sounds("dog") == ["d", "o_short", "g"]
    assert sounds("saw") == ["s", "aw"]          # aw has its own clip; "or" has an r
    assert sounds("box") == ["b", "o_short", "ks"]
    assert sounds("snow")[-1] == "oa" and sounds("cow")[-1] == "ow"


def test_streak_achievements_repeat(client):
    c, main = client
    def mission(day):
        main.store.put_docs("missions", [{"id": day, "iso_week": main.economy.iso_week(__import__("datetime").date.fromisoformat(day)),
                                          "chosen": ["spelling"], "done": {}, "completed_at": f"{day}T17:00:00+00:00"}])
    for d in ["2026-10-01", "2026-10-02", "2026-10-03"]:
        mission(d)
    awards = main.achievements.check(main.store, main.load_settings())
    assert [a["id"] for a in awards if a.get("achievement") == "on-a-roll"] == ["on-a-roll#1"]
    for d in ["2026-10-10", "2026-10-11", "2026-10-12", "2026-10-13", "2026-10-14"]:
        mission(d)
    ids = {a["id"] for a in main.achievements.check(main.store, main.load_settings())}
    assert {"on-a-roll#2", "high-five#1"} <= ids
    shelf = {i["id"]: i for i in c.get("/api/trophies").json()["items"]}
    assert shelf["on-a-roll"]["times"] == 2


def test_marathon_is_earned_once_a_day_and_counted(client):
    c, main = client
    def play_everything():
        settings = main.load_settings()
        awards = []
        for a in ["spelling"] + settings["mission"]["extras"]:
            main.missions.complete_activity(main.store, settings, a)
            awards.append([x for x in main.achievements.check(main.store, settings) if x["achievement"] == "marathon"])
        return awards

    def yesterday():  # move today's awards and mission a day back
        for e in main.store.docs("achievements").values():
            ts = datetime.fromisoformat(e["ts"]) - timedelta(days=1)
            main.store.put_docs("achievements", [{**e, "ts": ts.isoformat()}])
        m = main.missions.get_today(main.store)
        main.store.put_docs("missions", [{**m, "done": {}, "plays": {}}])

    c.post("/api/mission/choose", json={"extras": ["split", "match"]})
    awards = play_everything()
    assert not any(awards[:-1]) and [(a["id"], a["credits"]) for a in awards[-1]] == [("marathon#1", 20)]
    assert not any(play_everything())  # once a day
    yesterday()
    assert not main.achievements.check(main.store, main.load_settings())
    assert [a["times"] for a in play_everything()[-1]] == [2]
    shelf = {i["id"]: i for i in c.get("/api/trophies").json()["items"]}
    assert shelf["marathon"]["times"] == 2 and shelf["marathon"]["today"]


def test_bonus_replays_earn_capped_credits(client):
    c, main = client
    c.post("/api/mission/choose", json={"extras": ["split", "match"]})
    first = c.post("/api/split/finish").json()["awards"]
    assert any(a.get("source") == "activity" for a in first)
    settings = main.load_settings()
    repeat, cap = settings["credits"]["activity_repeat"], settings["credits"]["repeat_daily_cap"]
    earned = 0
    for _ in range(cap // repeat + 3):
        aw = c.post("/api/split/finish").json()["awards"]
        earned += sum(a["amount"] for a in aw if a.get("source") == "activity_repeat")
    assert earned == cap
    assert c.get("/api/home").json()["repeat_credits"] == 0


def test_retuned_thresholds_hide_stale_awards(client):
    c, main = client
    main.store.put_docs("achievements", [{"id": "same-letters-different-sound", "achievement": "same-letters-different-sound",
                                          "tier": None, "name": "x", "description": "x", "credits": 15,
                                          "ts": "2026-10-30T12:00:00-05:00"}])
    shelf = c.get("/api/trophies").json()
    assert shelf["items"] == [] and shelf["unearned"] == len(main_achievements())


def test_google_audio_batches_keep_word_and_sentence(client, monkeypatch):
    _, main = client
    from app import cli, tts_google
    monkeypatch.setattr(tts_google, "synthesize", lambda text, voice, rate: b"ID3" + bytes(1000))
    cli.generate_audio(main.store, "google", None, None, 0.9, 3)
    assert not cli.audio_queue(main.store.all_words(), main.load_settings(), media_dir=main.store.media_dir)
    (main.store.media_dir / "cat.chirp.mp3").write_bytes(b"ID3")        # a broken clip is queued again
    assert [(i["id"], i["reason"]) for i in cli.audio_queue(main.store.all_words(), main.load_settings(),
                                                           media_dir=main.store.media_dir)] == [("cat", "broken file")]
    for w in main.store.all_words().values():
        assert w["audio_source"] == w["sentence_audio_source"] == "google-chirp3"
        assert main.store.has_media(w["audio"]) and w["sentence_audio"].endswith(".sentence.chirp.mp3")


def test_new_items_notice_clears_when_aquarium_is_opened(client, monkeypatch):
    c, main = client
    new = lambda: c.get("/api/home").json()["new_items"]
    assert new() and new()             # stays until she looks
    c.get("/api/aquarium")
    assert not new()
    items = main.aquarium.catalog()
    monkeypatch.setattr(main.aquarium, "catalog", lambda: {**items, "kraken": {**items["guppy"], "id": "kraken"}})
    assert new()
    c.get("/api/aquarium")
    assert not new()


def test_limited_time_items_leave_the_shop_but_stay_hers(client, monkeypatch):
    c, main = client
    day = lambda d: monkeypatch.setattr(main.aquarium, "today", lambda: d)
    listed = lambda: {i["id"]: i for i in c.get("/api/aquarium").json()["shop"]}
    main.economy.award(main.store, "test", 1000)
    last = main.aquarium.catalog()["christmas-tree"]["until"]
    day(last)
    assert listed()["christmas-tree"]["limited"] and not listed()["castle"]["limited"]
    for item in ("christmas-tree", "bg-christmas"):
        assert c.post("/api/aquarium/buy", json={"item": item}).status_code == 200
    day(last + timedelta(days=1))
    shop = listed()
    assert "christmas-tree" not in shop and "little-christmas-tree" not in shop
    assert shop["bg-christmas"]["owned"] and not shop["bg-christmas"]["limited"]
    assert c.post("/api/aquarium/buy", json={"item": "christmas-tree"}).status_code == 400
    view = c.get("/api/aquarium").json()["project"]
    assert [i["item"] for i in view["items"]] == ["christmas-tree"]
    for bg in (None, "bg-christmas"):
        assert c.post("/api/aquarium/use", json={"slot": "background", "item": bg}).status_code == 200


def test_tank_upgrades_carry_over_and_stock_look_returns(client):
    c, main = client
    main.economy.award(main.store, "test", 500)
    c.post("/api/aquarium/buy", json={"item": "bg-reef"})
    c.post("/api/aquarium/buy", json={"item": "guppy"})
    assert c.post("/api/aquarium/use", json={"slot": "background", "item": None}).json()["project"]["tank"]["background"] is None
    c.post("/api/aquarium/archive", json={"name": "First"})
    view = c.get("/api/aquarium").json()
    assert next(i for i in view["shop"] if i["id"] == "bg-reef")["owned"]          # still hers in the new tank
    assert c.post("/api/aquarium/buy", json={"item": "bg-reef"}).status_code == 400  # no paying twice
    view = c.post("/api/aquarium/use", json={"slot": "background", "item": "bg-reef"}).json()
    assert view["project"]["tank"]["background"] == "bg-reef"


def test_saved_progress_lasts_until_midnight(client, monkeypatch):
    from datetime import date
    c, main = client
    monkeypatch.setattr(main.scheduler, "today", lambda: date(2026, 11, 9))
    assert c.get("/api/saved/spelling").json()["state"] is None
    assert c.post("/api/saved/nope", json={"state": {}}).status_code == 404
    c.post("/api/saved/spelling", json={"state": {"idx": 7, "label": "7 of 25 words"}})
    c.post("/api/saved/split", json={"state": {"idx": 2}})
    assert c.get("/api/saved/spelling").json()["state"]["idx"] == 7
    assert c.get("/api/home").json()["saved"] == {"spelling": "7 of 25 words", "split": "in progress"}
    c.post("/api/split/finish", json={})                               # finishing clears it
    assert c.get("/api/saved/split").json()["state"] is None
    monkeypatch.setattr(main.scheduler, "today", lambda: date(2026, 11, 10))   # past midnight: start over
    assert c.get("/api/saved/spelling").json()["state"] is None
    assert c.get("/api/home").json()["saved"] == {}
    assert c.get("/api/balance").json() == {"balance": credits(main)}


def _earned(main):
    return set(main.store.docs(main.achievements.EARNED))


def test_merged_and_levelled_achievements_dont_pay_twice(client, monkeypatch):
    c, main = client
    now = datetime.now().astimezone().isoformat()
    # Earned under the old names: Lucky 13 and a single-level Hot Streak.
    main.store.put_docs(main.achievements.EARNED, [
        {"id": old, "achievement": old, "tier": None, "name": old, "description": "", "credits": 0, "ts": now}
        for old in ("first-splash", "lucky-13", "hot-streak")])
    stats = {"missions_completed": 13, "first_try_streak": 30}
    monkeypatch.setattr(main.achievements, "compute_stats", lambda store, settings: stats)
    awards = main.achievements.check(main.store, main.load_settings())
    assert {a["id"] for a in awards} == {"hot-streak@25"}          # not @10 again, and no mission milestones
    shelf = {i["id"]: i for i in main.achievements.shelf(main.store)["items"]}
    assert shelf["mission-milestones"]["earned_tiers"] == [1, 13]
    assert shelf["hot-streak"]["earned_tiers"] == [10, 25]
    stats["missions_completed"] = 50
    assert {a["id"] for a in main.achievements.check(main.store, main.load_settings())} == {"mission-milestones@50"}


def test_activity_achievements(client, monkeypatch):
    c, main = client
    s = main.store
    monkeypatch.setattr(main.chains, "change_chains", lambda: [["cat", "hat", "hit"]])
    step = lambda sess, a, b, ok, homophone=False: {"session": sess, "from": a, "target": b, "typed": b,
                                                   "attempt": 1, "correct": ok, "homophone": homophone}
    s.append(main.chains.RESULTS, [
        step("s1", "cat", "hat", True), step("s1", "hat", "hit", True),                    # unbroken
        step("s2", "cat", "hat", False, True), step("s2", "cat", "hat", True), step("s2", "hat", "hit", True),  # sound-alike is fine
        step("s3", "cat", "hat", False), step("s3", "cat", "hat", True), step("s3", "hat", "hit", True),       # a mistake
        step("s4", "cat", "hat", True),                                                    # not finished
    ])
    s.append(main.slicer.RESULTS, [
        {"session": "a", "word": "unhappy", "got_it": True, "attempt": 1, "clean": True, "ts": "x"},
        {"session": "a", "word": "unhappy", "got_it": True, "attempt": 2, "clean": True, "ts": "x"},
        {"session": "a", "word": "rebuild", "got_it": False, "attempt": 1, "clean": False, "ts": "x"},
    ])
    size = main.radar.options(main.load_settings())["pairs_per_frequency"]
    radar = lambda sess, freq, right: {"session": sess, "freq": freq, "tier": 1, "word": "w", "right": right, "ts": "x"}
    s.append(main.radar.RESULTS, [radar("r1", "A", True)] * size + [radar("r1", "B", True)] * (size - 1)
             + [radar("r1", "B", False)])
    s.put_progress([{"id": "cat", "retired": True, "lapses": 6},
                    {"id": "ship", "retired": True, "lapses": 2}])
    stats = main.achievements.compute_stats(s, main.load_settings())
    assert (stats["chains_finished"], stats["unbroken_chains"]) == (3, 2)
    assert (stats["words_sliced"], stats["clean_cuts"]) == (2, 1)
    assert (stats["radar_perfect_blocks"], stats["impossible_spotted"]) == (1, size - 1)
    assert stats["comeback_words"] == 1
    got = {a["id"] for a in main.achievements.check(s, main.load_settings())}
    assert {"chain-reaction@1", "unbroken-chain#1", "unbroken-chain#2", "clean-cut", "radar-ace#1",
            "comeback-word#1"} <= got


def test_slicer_reports_clean_words(client):
    c, main = client
    word = main.slicer.words()[0]["word"]
    c.post("/api/slicer/said", json={"session": "s", "word": word, "got_it": True, "attempt": 1, "clean": True})
    assert main.store.records(main.slicer.RESULTS)[-1]["clean"] is True


def test_collector_swap_meet_and_daily_fish_whisperer(client):
    c, main = client
    main.economy.award(main.store, "test", 500)
    uid = c.post("/api/aquarium/buy", json={"item": "guppy"}).json()["project"]["items"][0]["uid"]
    c.post("/api/aquarium/stash", json={"uid": uid})
    c.post("/api/aquarium/place", json={"uid": uid})                     # same tank: not a swap
    assert "swap-meet" not in _earned(main)
    c.post("/api/aquarium/stash", json={"uid": uid})
    c.post("/api/aquarium/buy", json={"item": "neon-tetra"})
    c.post("/api/aquarium/archive", json={"name": "Old"})
    awards = c.post("/api/aquarium/place", json={"uid": uid}).json()["awards"]
    assert any(a["id"] == "swap-meet" for a in awards)
    assert main.achievements.compute_stats(main.store, main.load_settings())["fish_collected"] == 2

    first = c.post("/api/fish-whisperer").json()["awards"]
    assert [a["id"] for a in first if a["achievement"] == "fish-whisperer"] == ["fish-whisperer#1"]
    assert not c.post("/api/fish-whisperer").json()["awards"]             # once a day


def test_items_roll_into_the_shop_on_their_from_date(client, monkeypatch):
    c, main = client
    day = lambda d: monkeypatch.setattr(main.aquarium, "today", lambda: d)
    listed = lambda: {i["id"]: i for i in c.get("/api/aquarium").json()["shop"]}
    first = main.aquarium.catalog()["narwhal"]["from"]
    main.economy.award(main.store, "test", 1000)
    day(first - timedelta(days=1))
    assert "narwhal" not in listed()
    assert c.post("/api/aquarium/buy", json={"item": "narwhal"}).status_code == 400
    assert not c.get("/api/home").json()["new_items"]
    day(first)
    assert c.get("/api/home").json()["new_items"]                   # the badge on the home screen
    assert listed()["narwhal"]["new"] and not listed()["castle"]["new"]
    assert c.post("/api/aquarium/buy", json={"item": "narwhal"}).status_code == 200
    day(first + timedelta(days=main.aquarium.NEW_FOR_DAYS))
    assert "narwhal" in listed() and not listed()["narwhal"]["new"]


def test_new_items_come_two_a_week_in_each_category():
    from collections import Counter
    from app import aquarium
    weeks = Counter((i["category"], i["from"]) for i in aquarium.shop()["item"] if "from" in i)
    assert set(weeks.values()) <= {1, 2} and sum(weeks.values()) == 25
    assert min(d for _, d in weeks) == date(2026, 12, 30)


def test_tank_effects_switch_on_and_off(client, monkeypatch):
    c, main = client
    monkeypatch.setattr(main.aquarium, "today", lambda: date(2027, 2, 1))
    main.economy.award(main.store, "test", 1000)
    assert c.post("/api/aquarium/use", json={"slot": "effect", "item": "fx-bubbles"}).status_code == 400   # not hers yet
    tank = c.post("/api/aquarium/buy", json={"item": "fx-bubbles"}).json()["project"]["tank"]
    assert tank["effects"] == ["fx-bubbles"]                       # on as soon as it's bought
    off = c.post("/api/aquarium/use", json={"slot": "effect", "item": "fx-bubbles", "on": False}).json()
    assert off["project"]["tank"]["effects"] == []
    assert c.post("/api/aquarium/use", json={"slot": "effect", "item": "bg-reef"}).status_code == 400
    assert c.post("/api/aquarium/use", json={"slot": "effect", "item": "fx-bubbles"}).json()["project"]["tank"]["effects"] == ["fx-bubbles"]


def test_message_in_a_bottle_is_one_note_a_day(client, monkeypatch):
    c, main = client
    note = lambda: c.get("/api/aquarium/bottle").json()["message"]
    day = lambda d: monkeypatch.setattr(main.aquarium, "today", lambda: d)
    start = date(2027, 1, 1)
    day(start)
    assert note() == note() and note() in main.aquarium.BOTTLE_NOTES     # the same note all day
    notes = []
    for n in range(len(main.aquarium.BOTTLE_NOTES)):
        day(start + timedelta(days=n))
        notes.append(note())
    assert sorted(notes) == sorted(main.aquarium.BOTTLE_NOTES)          # every note once before any repeats
