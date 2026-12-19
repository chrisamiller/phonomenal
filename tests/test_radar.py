import random

import pytest

from app import phonics, radar
from tests.test_gamification import REAL_CMUDICT, client  # noqa: F401  (fixture)

OPTS = radar.DEFAULTS


def answers(freq, tier, rights):
    words = [p["word"] for p in radar.all_pairs() if (p["freq"], p["tier"]) == (freq, tier)]
    return [{"freq": freq, "tier": tier, "word": words[i % len(words)], "right": r, "ts": str(i)}
            for i, r in enumerate(rights)]


def test_list_is_well_formed():
    pairs = radar.all_pairs()
    assert len({(p["freq"], p["word"]) for p in pairs}) == len(pairs)
    for f in radar.FREQUENCIES:
        for t in radar.TIERS:
            assert sum((p["freq"], p["tier"]) == (f, t) for p in pairs) >= 30, (f, t)
    for p in pairs:
        (a, b), (c, d) = p["good"], p["bad"]
        assert p["word"] != p["foil"] and a < b and c < d, p
        # Swapping the marked part turns one word into the other.
        assert p["word"][:a] + p["foil"][c:d] + p["word"][b:] == p["foil"], p
        assert "{" not in p["tag"] and not p["tag"].endswith("."), p
        assert p["sentence"].count("___") == (1 if p["sentence"] else 0), p
        assert not p["sentence"] or p["freq"] == "A", p


@pytest.mark.parametrize("line", ["rain rane", "rain t[rane]", "rain r[ane] x", "now n[e]ow"])
def test_bad_pairs_are_refused(line):
    with pytest.raises(ValueError):
        radar._pair(line, "", "")


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_real_words_are_real():
    cmu = phonics.cmudict()
    for p in radar.all_pairs():
        if p["freq"] == "A":
            assert p["word"] in cmu, p
            if p["sentence"]:
                assert cmu[p["word"]] == cmu[p["foil"]], p


def test_tier_moves_with_the_answers():
    tier = lambda rs: radar.current_tier(rs, "A", OPTS)  # noqa: E731
    assert tier([]) == 1
    assert tier(answers("A", 1, [True] * 9)) == 1               # not enough to tell yet
    up = answers("A", 1, [True] * 8 + [False] * 2)
    assert tier(up) == 2
    assert tier(answers("B", 1, [True] * 10)) == 1              # the two halves are separate
    assert tier(up + answers("A", 2, [True, False] * 5)) == 1   # half wrong: back down
    assert tier(up + answers("A", 2, [True] * 7 + [False] * 3)) == 2
    assert tier(up + answers("A", 1, [False] * 10)) == 2        # review pairs from other tiers don't count
    assert tier(answers("A", 1, [False] * 10)) == 1
    top = [r for t in (1, 2, 3, 4) for r in answers("A", t, [True] * 10)]
    assert tier(top) == 4


def test_session_mixes_review_and_fresh_pairs(client):  # noqa: F811
    _, main = client
    main.store.append(radar.RESULTS, answers("A", 1, [False] * 5))
    missed = {r["word"] for r in main.store.records(radar.RESULTS)}
    s = radar.new_session(main.store, {}, random.Random(1))
    assert [i["freq"] for i in s["items"]] == ["A"] * 12 + ["B"] * 12
    words = [i["word"] for i in s["items"] if i["freq"] == "A"]
    assert len(set(words)) == 12
    assert len(missed & set(words)) == 3                        # the rest wait their turn
    assert {i["tier"] for i in s["items"]} == {1}


def test_play_through(client):  # noqa: F811
    c, main = client
    s = c.post("/api/radar/session").json()
    first = s["items"][0]
    for i in s["items"]:
        r = c.post("/api/radar/answer", json={
            "session": s["session"], "freq": i["freq"], "word": i["word"], "right": i is not first})
        assert r.status_code == 200
    assert c.post("/api/radar/answer", json={
        "session": "x", "freq": "A", "word": "zzz", "right": True}).status_code == 400
    done = c.post("/api/radar/finish").json()
    assert done["tiers"]["A"]["tier"] == done["tiers"]["B"]["tier"] == 2
    report = c.get("/api/progress").json()["radar"]
    assert [(r["tier"], r["answered"], r["right"], r["current"]) for r in report["tiers"]] == [
        (1, 12, 11, False), (2, 0, 0, True), (1, 12, 12, False), (2, 0, 0, True)]
    assert [m["word"] for m in report["misses"]] == [first["word"]]


def test_saved_session_is_dropped_if_the_list_changed(client):  # noqa: F811
    c, _ = client
    s = c.post("/api/radar/session").json()
    c.post("/api/saved/radar", json={"state": s})
    assert c.get("/api/saved/radar").json()["state"]["session"] == s["session"]
    s["items"][0]["tag"] = "an old tag"
    c.post("/api/saved/radar", json={"state": s})
    assert c.get("/api/saved/radar").json()["state"] is None


def test_clips_stay_out_of_the_spelling_list(client):  # noqa: F811
    _, main = client
    assert "snake" in radar.missing_clips(main.store)
    main.store.save_media(radar.clip_name("snake"), b"x")
    assert "snake" not in radar.missing_clips(main.store)
    assert radar.clips(main.store, ["snake", "brave"]) == {"snake": "radar/snake.mp3"}
    assert "snake" not in main.store.all_words()


def test_made_up_words_have_no_sound(client):  # noqa: F811
    _, main = client
    made_up = {p["word"] for p in radar.all_pairs() if p["freq"] == "B"}
    assert made_up and not made_up & set(radar.missing_clips(main.store))
    for w in made_up:
        main.store.save_media(radar.clip_name(w), b"x")
    items = radar.new_session(main.store, {})["items"]
    assert len([i for i in items if i["freq"] == "B"]) == 12
    assert not any(i["audio_url"] for i in items if i["freq"] == "B")
