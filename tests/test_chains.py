import pytest

from app import chains, phonics
from app.match import HETERONYMS
from tests.test_gamification import REAL_CMUDICT, client  # noqa: F401  (fixture)


def test_say_chains_load():
    got = chains.say_chains()
    assert len(got) == 100 and all(len(c) == 6 and all(c) for c in got)
    assert got[0] == ["chain", "choin", "shoin", "shoun", "shout", "shoot"]     # nonsense-word stars removed


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_change_chains_are_real_words_one_change_apart():
    d = phonics.cmudict()
    assert len(chains.change_chains()) == 200
    for c in chains.change_chains():
        assert len(c) == 6 and len(set(c)) == 6, c
        assert not set(c) & HETERONYMS and all(w in d for w in c), c
        for a, b in zip(c, c[1:]):
            assert chains.is_one_change(a, b), (a, b)


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_one_change():
    one = chains.is_one_change
    assert one("coach", "couch") and one("bake", "bike") and one("lap", "clap")
    assert not one("catch", "coach") and not one("lick", "lake")        # a second sound is respelled
    assert not one("flute", "float") and not one("cream", "crime") and not one("hop", "hope")   # silent e


def test_one_sound_apart():
    one = chains.is_one_sound_apart
    assert one(["K", "AE", "T"], ["K", "AE", "P"]) and one(["R", "UW", "M"], ["B", "R", "UW", "M"])
    assert not one(["K", "AE", "T"], ["K", "AE", "T"])
    assert not one(["K", "AE", "T"], ["M", "AE", "P"]) and not one(["AE", "T"], ["T", "AE", "P"])


def test_say_is_a_resource_not_an_activity(client):  # noqa: F811
    c, main = client
    assert c.get("/say").status_code == 200 and 'href="/say"' in c.get("/progress").text
    before = c.get("/api/home").json()
    # The least-played chains come first, so nothing repeats until all 100 have been shown.
    assert len({tuple(c.post("/api/say/chain").json()["words"]) for _ in range(100)}) == 100
    assert c.get("/api/home").json() == before and "say" not in before["extras"]
    assert c.post("/api/mission/choose", json={"extras": ["say", "split"]}).status_code == 400


def test_mission_chosen_before_say_was_removed_can_finish(client):  # noqa: F811
    c, main = client
    assert c.post("/api/mission/choose", json={"extras": ["change", "split"]}).status_code == 200
    m = main.missions.get_today(main.store)
    main.store.put_docs(main.missions.MISSIONS, [{**m, "chosen": ["spelling", "change", "say"]}])
    assert c.get("/api/home").json()["mission"]["chosen"] == ["spelling", "change"]
    c.post("/api/change/finish")
    c.post("/api/activity/done", json={"activity": "spelling"})
    assert c.get("/api/home").json()["mission"]["completed_at"]


def test_chain_games(client):  # noqa: F811
    c, _ = client
    sess = c.post("/api/change/session").json()
    assert len(sess["chains"]) == 3
    start, target = (w["word"] for w in sess["chains"][0][:2])
    body = {"session": sess["session"], "start": start, "target": target, "attempt": 1}
    assert c.post("/api/change/answer", json={**body, "typed": f" {target.title()} "}).json()["correct"]
    assert not c.post("/api/change/answer", json={**body, "typed": start}).json()["correct"]
    assert c.post("/api/change/answer", json={**body, "target": "zebra", "typed": "zebra"}).status_code == 400
    assert any(a.get("detail") == "change" for a in c.post("/api/change/finish").json()["awards"])


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_homophone_is_not_a_miss(client):  # noqa: F811
    c, _ = client
    r = c.post("/api/change/answer", json={"session": "x", "start": "stool", "target": "steal", "typed": "steel", "attempt": 1})
    assert r.json() == {"correct": False, "homophone": True}


def test_change_can_be_chosen_and_saved(client):  # noqa: F811
    c, _ = client
    assert c.post("/api/mission/choose", json={"extras": ["change", "split"]}).status_code == 200
    assert c.post("/api/saved/change", json={"state": {"idx": 1, "label": "1 of 10 words"}}).status_code == 200
    assert c.get("/api/saved/change").json()["state"]["idx"] == 1
    # A session whose chain is no longer in the file can't be finished, so it isn't resumed.
    c.post("/api/saved/change", json={"state": {"idx": 1, "chains": [[{"word": "cat"}, {"word": "cap"}]]}})
    assert c.get("/api/saved/change").json()["state"] is None
