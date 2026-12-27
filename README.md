# Phonomenal

A spelling and phonics practice app.

Each day is a **mission**: 20 spelling words plus two other activities the student picks (writing,
sound splitting, sound match, changing words one sound at a time, slicing up long words,
spotting the spelling that looks right). Finished activities earn credits for decorating an
aquarium, with achievements along the way and a weekly goal of 5 practice days. An activity
finished twice in a week isn't offered for the mission again until Monday. After the mission is done,
any game can be played for bonus credits (replays are capped per day).
Design notes: `docs/gamification.md`.

The spelling part is adaptive spaced-repetition practice. The child hears a word (and optionally a
sentence), types it, and gets instant feedback. After a correct answer they say how it felt
(Easy / A little hard / I guessed), which sets when the word comes back. Words they miss are
practised right away ("look, cover, write") and come back later in the same session.

## Run it locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload --port 8811
```

Open http://127.0.0.1:8811 for practice. The grown-ups' page is http://127.0.0.1:8811/progress
(not linked from the practice page). Teachers see it for their own students. It shows word progress, the credits economy, earned
achievements, and a writing export. It also links to "Say it out loud" (`/say`): word chains to read
with the student. That isn't part of the mission and earns no credits.

**Signing in:** every page needs a sign-in, with a user name and password. There are three kinds of account:
- **Students** use the practice pages, and only ever see their own progress, credits and aquarium.
- **Teachers** use the grown-ups' page (`/progress`). They see only their own students, can add students,
  and can change their students' passwords.
- **The owner** (you) sees every student, adds teachers, decides who teaches whom, and can reset the demo.

There's also a **demo** student that anyone can be given. It starts with 300 coins and starts fresh every day
(see `[demo]` in `settings.toml`).

Accounts are made on the command line, or on the grown-ups' page under **Accounts**:

```bash
.venv/bin/python -m app.cli user add admin --role owner --name Admin      # first: the owner
.venv/bin/python -m app.cli user add chris --role teacher --name Chris
.venv/bin/python -m app.cli user add lexi --role student --name Lexi --teacher chris   # her existing progress is kept
.venv/bin/python -m app.cli user demo                                    # create (or reset) the demo
.venv/bin/python -m app.cli user list
```

**Difficulty:** adding a student asks a few questions: their grade, spelling words a day, other activities
a day, and time zone. The grade picks where new words start, at the level whose words are closest to that
grade. On the grown-ups' page, **Difficulty** has four controls for each student: the starting level,
words per session, new words per session, and activities a day. They override `settings.toml` for that
student only, and "Back to the defaults" clears them. It also shows how the last 7 practice days went, on
first tries. Missing a lot suggests making it easier, and getting nearly everything right suggests making
it harder, each with an Apply button (see `[recommendations]` in `settings.toml`). The demo starts at about
3rd grade (`[demo] grade`).

**Their own words:** on the grown-ups' page, a teacher can paste a list of words for a student, one per
line, optionally followed by a sentence after a comma. Up to a set number of them (default 1, changeable
there) come into each session, whatever their level. Words already in the word list are just added to the
student's list. New ones join the word list marked private, so they only come up for students who have them
on their list. Existing sentences are never replaced. New words use the device's voice until
`generate-audio` makes clips for them; they're already in its queue.

**Time zones:** "today" (the mission, the weekly goal, credits per day, when the practice day moves on)
follows the student's time zone. That's their own if one is set, otherwise their teacher's, otherwise
`[time] timezone` in `settings.toml` (America/Chicago). Set them under **Accounts** on the grown-ups'
page, or with `python -m app.cli user tz NAME America/New_York` (leave out the zone to go back to the usual one).

Until the first account exists, the original single sign-in still works. That's the name in `[auth]` in
`settings.toml` ("Lexi", not case-sensitive) with the password from `SPELLING_PASSWORD`, and it can use
every page. Creating the owner account turns it off. People stay signed in on a device for a year.
Changing a password signs that person out everywhere else. New passwords need at least 8 characters, and
after 10 wrong tries a name can't sign in for 15 minutes (devices already signed in aren't affected).
Both pages have a Sign out link. The cookie is signed with a random key saved as `data/secret_key`. `SPELLING_AUTH=off` turns sign-in off.

**Deploying:** `docs/deploy-gcp.md` covers Cloud Run, Cloud Storage and Firestore. The app and every
command-line tool use `data/db.json` by default, or Firestore with `SPELLING_STORE=firestore`.

**Students:** the word list, audio, writing prompts and word levels are shared. Everything else (word
progress, the practice-day clock, missions, credits, the aquarium, achievements, game results) is kept
separately for each student. For now every request is the original student's (the `[auth]` name,
lower-cased: `lexi`); per-student sign-in comes next. Data from before students existed has to be moved
once with `migrate-multiuser`. The app won't start until that's done. The command saves a copy first, to
`data/db.backup-before-multiuser-….json`.

**Backups:** the grown-ups' page has an **Export backup** link that downloads that student's data, plus
the shared word list, as one JSON file. `export-backup` on the command line saves everything, every
student included, in the same format as `data/db.json`. `restore-backup` loads either kind back into either
store. With `--student ID`, it replaces only that student's data. It saves the current data to
`data/db.backup-before-restore-….json` first.

**Full snapshots:** `./snapshot.sh create` saves everything in one private file,
`backups/phonomenal-snapshot-….tar.gz`: the project folder and git history, the live database, the audio and the
live app image. `check`, `restore-code`, `restore-data`, `restore-media` and `restore-app` use that file; the
top of `snapshot.sh` explains each one. Database restores are exact, whichever version of the app made the data.

**Testing locally:** `./reset_local_db.sh [student]` starts a fresh day: no mission chosen, nothing done yet today,
and 1000 coins. It only changes `data/db.json`, never the live database.

To try it on a phone or Chromebook on the same Wi-Fi, run with `--host 0.0.0.0` and open
`http://<your-mac's-IP>:8811`.

**Android tip:** turn off keyboard suggestions/autocorrect for the child's keyboard
(Gboard → Settings → Text correction). The page asks the browser not to autocorrect, but
some keyboards still suggest words.

## Words and audio

Everything lives in `data/`: `data/db.json` (words, and each student's progress and review log) and `data/media/` (audio).

```bash
.venv/bin/python -m app.cli import-anki anki_data/*.apkg   # seed from Anki decks (already done)
.venv/bin/python -m app.cli add new_words.csv              # add words / sentences
.venv/bin/python -m app.cli export all_words.csv           # dump the word list
.venv/bin/python -m app.cli stats [--student ID]
.venv/bin/python -m app.cli import-prompts prompts.txt     # (re)load writing prompts
.venv/bin/python -m app.cli build-phonics                  # rebuild sound-splitting data
.venv/bin/python -m app.cli rank-words --show 100 [--csv ranks.csv]  # difficulty levels for new words
.venv/bin/python -m app.cli audio-queue                    # clips still needing good audio
.venv/bin/python -m app.cli export-backup [file.json] [--student ID]  # everything (or one student) as one JSON file
.venv/bin/python -m app.cli restore-backup file.json [--student ID]   # replace everything (or one student) with a backup (asks first)
.venv/bin/python -m app.cli migrate-multiuser [--student lexi]       # once: move single-user data under a student
.venv/bin/python -m app.cli generate-audio --engine google  # make them (see below)
.venv/bin/python -m app.cli prune-media [--delete]         # old clips no word uses
```

**Natural-sounding audio:** `docs/google-tts.md` explains how to set up Google Cloud, choose a
Chirp 3 HD voice (`tts-sample`), and generate every word and sentence clip. It's about
62k characters, which fits in the free tier.

## Tuning

These files are read on each request, so no restart is needed:

| File | What it controls |
|---|---|
| `settings.toml` | spelling scheduling, session size, mission rules, credit amounts, writing rules |
| `shop.toml` | aquarium items and prices |
| `achievements.toml` | achievements, their thresholds and their credits |
| `prompts.txt` | writing prompts; re-run `import-prompts` after editing |

Sound splitting and sound match use the CMU Pronouncing Dictionary (`data/phonics/cmudict.dict`, BSD licence).
Sound-match sounds are listed in `app/sounds.txt`. The clips live in `phonics_sounds/` on this Mac
and in the media bucket under `phonics_sounds/` (the app reads them from there on Cloud Run); they
aren't in git. `python -m app.cli build-sound-intros` makes the spoken introductions ("The sound is
/s/, as in sun") in `phonics_sounds/intros/`. It needs ffmpeg and Google TTS; re-run it after editing
`app/sounds.txt`, then upload the clips:
`gcloud storage rsync --recursive phonics_sounds gs://$BUCKET/phonics_sounds`.

Word chains: "Say it out loud" uses `app/sound_change_chains.csv` (a trailing `*` marks a nonsense
word and isn't shown). "Change the word" uses `app/word_chains.txt`: one chain per line, 6 real words,
each one sound from the last. Restart the app after editing either file. Words with no recorded clip
use the browser's voice.

Word Slicer uses `app/slicer_words.txt` (the format is explained at the top of the file); restart
the app after editing it. `[slicer]` in `settings.toml` sets how many words a session has and how
often an easier one turns up. Most words share their spelling clip. `python -m app.cli slicer-audio`
lists the ones with no clip, and adding `--make` creates them with Google TTS in
`data/media/slicer/`. They don't join the spelling list. Upload them with the rest of `data/media`.

Word Radar uses `app/radar_words.txt` (the format is explained at the top of the file); restart the
app after editing it. `[radar]` in `settings.toml` sets the session length and when the level changes.
Clips work as they do for Word Slicer: `python -m app.cli radar-audio` lists the missing ones, and
`--make` creates them in `data/media/radar/`. Until then the browser's voice says those words.
Only real words have sound: the made-up ones are never said aloud.

CSV columns: `word,sentence,tags` (sentence and tags are optional; separate multiple tags with
`;`). Adding words or sentences never generates audio; missing clips join the audio queue
(`audio-queue`), and the browser's voice fills in until they exist. To change sentences:
`export`, edit the sentence column, then `add` the file back.

Capitalisation is kept: "May" (the month) and "may" are different words.

## How words are scheduled

- **Wrong answer** counts as "Again" (comes back the next day). The child can't mark a wrong answer as right.
- **Correct answer:** the button they pick maps to an FSRS rating (`[ratings]` in `settings.toml`).
- **Only the first try in a session counts.** Retries later in the session and cover-and-write practice are unscored.
- **Sessions mix difficulty** using `[session]` fractions:
  - easy words (low FSRS difficulty) for confidence;
  - medium words;
  - challenge words (high difficulty, missed last time, or brand new).
  
  A session starts and ends on an easy word. New words are limited per session and per day.
- **New words come easiest first** (`[ranking]` in `settings.toml`, `app/ranking.py`). `rank-words`
  gives every word a spelling-difficulty score:
  - how unexpected its letter patterns are, using letter-sound statistics from the whole list
  - syllables, suffix rules, length, and how common the word is
  - the grade of the list it came from

  Scores are split into 10 levels. Within a level, words that share a spelling pattern (all the
  "ai" words, say) come together.
  - Each session gets one of the student's own words (see Their own words), at most one irregular "heart" word,
    and a preview word from the next level once the current level is solid.
  - A homophone is never introduced within a week of its partner.
  - **Pacing:** when recent answers show the student is struggling, new words slow down or pause until
    reviews recover.
  - The grown-ups' page shows the student's current level, the pace, and the next new words.
  - **Overrides:** export the words, put a number in the `level` column, then `add` the file back.
  - **Setup:** run `rank-words` once after setting up (and after changing the weights). It needs
    `requirements-tools.txt` for word frequencies. Words added later are ranked automatically.
    Set `mode = "tags"` to go back to `new_word_order`.
- **Mastery:** a word retires after `min_streak` correct answers in a row once its FSRS stability reaches `min_stability_days`. Mastered words come back as occasional spot checks; a miss puts the word back into rotation.

All of these settings are in `settings.toml`, and edits apply on the next session with no restart.

## Layout

```
app/main.py       web API + page serving
app/missions.py   daily mission + weekly goal
app/economy.py    credit ledger + economy report
app/achievements.py  achievement rules (all computed from stored data)
app/writing.py    prompts, daily prompt, responses, export
app/phonics.py    letter-to-sound alignment for sound splitting
app/ranking.py    word difficulty levels for introducing new words
app/aquarium.py   decorating projects (aquarium), shop, gallery
app/match.py      sound match: clip mapping, rounds, scoring
app/chains.py     word chains: say it out loud, change the word
app/slicer.py     Word Slicer: word list, sessions, report
app/radar.py      Word Radar: pairs, levels, sessions, report
app/scheduler.py  FSRS wrapper, session mixing, mastery
app/grading.py    answer checking + letter highlighting
app/store.py      storage: LocalStore (data/db.json) or FirestoreStore; shared vs per-student data; backups
app/anki.py       .apkg reader
app/auth.py       sign-in (signed cookie)
app/tts.py        audio generation (macOS `say`)
app/tts_google.py audio generation (Google Chirp 3 HD)
app/cli.py        word-management commands
static/           the web app (plain HTML/CSS/JS modules in static/js, no build step)
```

## Tests

```bash
.venv/bin/python -m pytest -q
```

## License

MIT (see `LICENSE`). The CMU Pronouncing Dictionary in `data/phonics/` keeps its own BSD license
(`data/phonics/LICENSE`). `app/slicer_words.txt` was drafted with
[MorphoLex-en](https://github.com/hugomailhot/MorphoLex-en) and is licensed CC BY-NC-SA 4.0
(non-commercial, share-alike); see the credit at the top of the file.
The OpenDyslexic font in `static/fonts/` is © Abbie Gonzalez, under the SIL Open Font License 1.1
(`static/fonts/OFL.txt`).
