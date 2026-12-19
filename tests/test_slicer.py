import random

import pytest

from app import phonics, ranking, slicer
from tests.test_gamification import REAL_CMUDICT, client  # noqa: F401  (fixture)


def by_word(word):
    return next(w for w in slicer.words() + slicer.traps() if w["word"] == word)


def test_list_is_well_formed():
    words, traps = slicer.words(), slicer.traps()
    assert len(words) == 190 and len(traps) == 20
    assert len({w["word"] for w in words + traps}) == 210
    for w in words:
        root = w["root"]
        assert w["prefix"] or w["suffix"], w
        assert "".join(w["slices"]) == root and "".join(w["say"]) == w["word"], w
        voiced = [d for d in w["dots"] if not d["silent"]]
        assert len(voiced) == len(w["slices"]) >= 2 and len(w["cuts"]) == len(w["slices"]) - 1, w
        ends = [c["at"] for c in w["cuts"]] + [len(root)]
        for start, end in zip([0, *ends], ends):        # one dot in every slice
            assert sum(start <= d["at"] and d["at"] + len(d["text"]) <= end for d in voiced) == 1, w
        dotted = {i for d in w["dots"] for i in range(d["at"], d["at"] + len(d["text"]))}
        assert all(i in dotted or root[i - 1:i + 1] == "qu" for i, c in enumerate(root) if c in "aeiou"), w
    for t in traps:
        edge = t["word"].startswith if t["at_start"] else t["word"].endswith
        assert edge(t["trap"]) and len(t["trap"]) < len(t["word"]), t


@pytest.mark.skipif(not REAL_CMUDICT.exists(), reason="CMU dictionary not downloaded")
def test_roots_are_words_with_that_many_syllables():
    d = phonics.cmudict()
    for w in slicer.words():
        assert len(w["slices"]) == sum(p in ranking.VOWEL_PHONES for p in d[w["root"]]), w


def test_either_side_of_a_lone_consonant():
    assert by_word("finished")["cuts"] == [{"at": 3, "also": 2}]
    assert by_word("bothering")["cuts"] == [{"at": 4, "also": 2}]      # th stays together
    assert by_word("suddenly")["cuts"] == [{"at": 3, "also": None}]
    assert by_word("recycle")["cuts"] == [{"at": 2, "also": None}]     # -cle
    assert by_word("disorderly")["cuts"] == [{"at": 2, "also": None}]  # or


def test_ed_joins_the_last_syllable_unless_its_own_beat():
    assert by_word("happened")["say"] == ["hap", "pened"]
    assert by_word("connected")["say"] == ["con", "nect", "ed"]
    assert by_word("connection")["say"] == ["con", "nect", "ion"]


def test_mostly_hard_words_with_no_repeats(client):  # noqa: F811
    _, main = client
    hard = sum(w["level"] == 3 for w in slicer.words())
    cfg = {"words_per_session": 3, "traps_per_session": 1, "easier_word_chance": 0.35}
    sessions = [slicer.new_session(main.store, cfg, random.Random(i))["items"] for i in range(hard // 3)]
    assert all(len(items) == 4 and "trap" not in items[0] for items in sessions)
    seen = [[w for w in items if "trap" not in w] for items in sessions]
    assert len({w["word"] for s in seen for w in s}) == 3 * len(sessions)
    assert all(w["level"] == 3 for s in seen for w in s[1:])
    assert 0 < sum(s[0]["level"] < 3 for s in seen) < len(seen) / 2


def test_play_a_session(client):  # noqa: F811
    c, _ = client
    sess = c.post("/api/slicer/session").json()
    assert len(sess["items"]) == 4 and sum("trap" in i for i in sess["items"]) == 1
    word = next(i["word"] for i in sess["items"] if "trap" not in i)
    said = {"session": sess["session"], "word": word}
    assert c.post("/api/slicer/said", json={**said, "got_it": False, "attempt": 1}).status_code == 200
    assert c.post("/api/slicer/said", json={**said, "got_it": True, "attempt": 2}).status_code == 200
    assert c.post("/api/slicer/said", json={**said, "word": "zebra", "got_it": True, "attempt": 1}).status_code == 400
    [row] = c.get("/api/progress").json()["slicer"]
    assert (row["word"], row["got_it"], row["tries"]) == (word, True, 2) and row["ts"]
    assert any(a.get("detail") == "slicer" for a in c.post("/api/slicer/finish").json()["awards"])


def test_saved_session_is_dropped_when_its_words_change(client):  # noqa: F811
    c, _ = client
    assert "slicer" in c.get("/api/home").json()["extras"]
    items = c.post("/api/slicer/session").json()["items"]
    c.post("/api/saved/slicer", json={"state": {"items": items, "idx": 1}})
    assert c.get("/api/saved/slicer").json()["state"]["idx"] == 1
    c.post("/api/saved/slicer", json={"state": {"items": [{**items[0], "word": "gone"}], "idx": 1}})
    assert c.get("/api/saved/slicer").json()["state"] is None


def test_clips_made_for_the_game_stay_out_of_the_spelling_list(client):  # noqa: F811
    c, main = client
    before = len(main.store.all_words())
    assert "superhuman" in slicer.missing_clips(main.store)
    main.store.save_media(slicer.clip_name("superhuman"), b"mp3")
    assert "superhuman" not in slicer.missing_clips(main.store)
    assert slicer.clips(main.store, [by_word("superhuman")])["superhuman"] == "slicer/superhuman.mp3"
    assert len(main.store.all_words()) == before
