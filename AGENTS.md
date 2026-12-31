# AGENTS.md — how to prepare material and maintain the project

Instructions for the agent (Claude Code or similar) that runs the library, prepares modules and maintains the
system. The learner studies **spoken** Mandarin (beginner, ~3 h/week). Their time goes to the language, not to
organisation.

## Principles (do not break)

1. **Audio-first.** Cards and exercises are built on the original native speech from the video. No synthetic
   voices.
2. **Quality over quantity.** 8–12 expressions per video (`config.toml → content.expressions_per_video`). Short
   complete phrases of 2–8 s, frequent vocabulary, reusable constructions, level i+1. Not a card for every word.
3. **Never destroy learning history.**
   - Don't delete Anki notes and don't change the `UID` field of existing notes. The only exception is made by the
     code itself (`anki.retract_unused`): the note of an expression that dropped out of every module on
     re-selection while it was still waiting suspended (module not started, 0 reviews, untouched by the user).
     Updating fields (`updateNoteFields`) doesn't reset intervals — it is the only allowed way to edit.
   - `expressions.uid` is computed once at creation and never recomputed (even if the text is corrected).
     Correcting the characters: update `hanzi` + `hanzi_norm` of the row first, then `selection.json`, then `cn build`
     — otherwise the build doesn't recognise the phrase and creates a second card.
   - Don't edit the tables `attempts`, `attempt_steps`, `clip_checks`, `conversations`, `reading_checks`, `order_checks` by hand.
   - The DB schema only grows (`db.COLUMNS`); columns/tables are never removed.
   - Before risky operations: `cn backup --tag <why>` (the pipeline backs up by itself).
4. **Idempotency.** Any command can be re-run: no duplicates appear (expression = normalised characters; Anki
   note = UID field).
5. **Recommendations, not restrictions.** The user can take any module in any mode.
6. Minimal infrastructure: Python + SQLite + a local web server. Don't add services without need.
7. **Bilingual UI (EN / RU; + ZH for visitors).** Switch in the header, choice stored in the `lang` cookie; without it the
   browser's language decides (Russian → RU, Chinese → ZH, anything else → EN), and `[ui] language` in config only
   when the browser sends none. **ZH** is a third, visitors' interface language: `tr`/`T` look the English text up in
   `cnlearn/i18n_zh.json`; after adding or changing UI strings run `cn i18n-zh` (translates only new strings with
   Claude; missing ones show in English). Content follows English in ZH mode. Strings with variables:
   `tr("… {n}", "… {n}").format(n=…)`, not f-strings. Any new UI text is written in both languages at once: in templates
   `{{ T("по-русски", "in English") }}`, in Python `i18n.tr(...)`, label sets as `i18n.LDict(ru={...}, en={...})`,
   in JS `T('…', '…')`. Module content stores field pairs `*_ru` / `*_en` (`summary`, `note`,
   `patterns.meaning`/`pattern_en`, `conversation.goal/topic`); pick the field with `pick(obj, "summary")`.
   For older modules without English: `cn translate`.
8. **No personal data in git.** `data/` (progress DB, clips cut from videos, transcripts), notes files,
   `STATUS.md`, cookies, `config.local.toml`, `CLAUDE.local.md` are git-ignored. Repository text (docs, comments,
   commit messages) is in English.

## Where things are

| Path | What |
|---|---|
| `cnlearn/` | code (pipeline, dashboard, Anki, recommendations) |
| `config.toml` / `config.local.toml` | shared defaults / personal overrides (git-ignored) |
| `data/learn.db` | SQLite: library, modules, expressions, attempts, conversations |
| `data/media/<video>/<uid>.mp3/.jpg` | audio clips and frames |
| `data/transcripts/<video>.json` | recognised speech (Whisper cache, with word timestamps) |
| `data/prepared/<video>/candidates.json` | phrase candidates with scores |
| `data/prepared/<video>/selection.json` | **source of truth for a module** (editable → `cn build`) |
| `data/prepared/<video>/vocab.json` | the author's slide vocabulary (`cn slides`) |
| `data/listen/` | background listening tracks (`listen.py`, rebuilt automatically when inputs change) |
| `data/backups/` | daily and pre-prepare DB backups (last 30) |
| `%LOCALAPPDATA%\cnlearn\` | venv, downloaded videos, Whisper models, job logs (outside the project on purpose) |
| `STATUS.md` | project state snapshot (`cn status --write`, git-ignored) |

## Commands

All commands: `cn <command>` (`cn.cmd` in the project root; `cn.exe` in the venv).

| Task | Command |
|---|---|
| Start the dashboard and open the browser | `cn open` (or the desktop shortcut) |
| Dashboard in the console (debugging) | `cn serve --reload` |
| Add a channel (+ auto-queue by regex) | `cn add-channel <url> --filter "Level 1"` |
| Refresh channel video lists | `cn refresh` |
| Add a video by URL | `cn add-video <url> [--order 1003.5]` |
| Add a local file | `cn add-local <path> --title ... [--transcript file.srt]` |
| Attach a transcript | `cn add-transcript <video_id> <file.srt/.vtt/.txt>` |
| Prepare the next module / several | `cn prepare --next 1` / `cn prepare --next 4` |
| Prepare a specific video | `cn prepare --video <id> [--reselect] [--force-asr]` |
| Rebuild a module after editing selection.json | `cn build <video_id>` |
| Re-check clip boundaries | `cn verify <video_id>` |
| Sync cards with Anki (+AnkiWeb) | `cn anki sync` |
| Anki status / pull expression statuses | `cn anki status` / `cn anki refresh` |
| Data quality check | `cn check` (fast) / `cn check --deep` (clip loudness) |
| Update STATUS.md | `cn status --write` |
| Current conversation prompt | `cn prompt` |
| Add English texts to modules (EN mode) | `cn translate [video_id] [--force]` |
| Add second-wave phrases to built modules | `cn extras [video_id] [--force]` (part of `cn prepare` for new ones) |
| Add the third wave to built modules | `cn extras --third [ids]`, then `cn remote sync --rebuild <ids>` |
| Tag expressions with grammar constructions | `cn grammar [--force]` (runs after `cn prepare` too) |
| Anki cards for single words the learner misses by ear | `cn remote sync --words 卧室,地方` |
| Prepare words for reading practice and word counters | `cn words [--force]` (runs after `cn prepare` too) |
| Read the author's vocabulary slides + key-word coverage | `cn slides [video_id] [--force]` (part of `cn prepare`) |
| Hosted copy: sync / code update / one-time setup | `cn remote sync [--prepare N] [--prefer remote\|local]` / `cn remote deploy` / `cn remote setup` |
| Copy the site's DB to the PC / bring a copy back | `cn remote backup` / `cn remote restore [file] [--pc-only]` |

The same operations are available in the dashboard → Library (run as background jobs; the log is shown on the job
page).

## Module preparation pipeline (what `cn prepare` does)

1. **Download** (yt-dlp, 480p into the local cache) or a local file. The author's subtitles (`zh*`) are used as a
   reference.
2. **Transcription:** faster-whisper `large-v3` on CUDA (float16, VAD, word timestamps) → `data/transcripts`.
   Attached `.srt/.vtt` provide timings; `.txt` is a reference text for correcting ASR errors.
3. **Segmentation:** sentences by punctuation and pauses + clauses by commas. A pause boundary is allowed only
   between jieba words and not after function words (在/把/的…): slow speakers pause inside words (卫…生间).
   Borders of Whisper's segments also end a clause: in many videos it writes no punctuation and stretches words over
   the pauses, so these borders are the only trace of where a phrase ends.
   Candidates with a dangling tail ("…，我", "…这是"), stutters ("我，我…") and bare subordinate clauses are
   penalised.
4. **Candidate scoring** (`candidates.py`): length 2–8 s, ASR confidence, pauses around (clean boundaries), word
   frequency (jieba), novelty (0–3 new words relative to `words`), repetition in the video, duplicates.
4a. **Author's slides** (`slides.py`): many videos end with vocabulary tables/cards (key words, extra words,
   sentence patterns). Slide frames are found in the last 40 % of the video (large light area that stays still),
   read by `claude -p` (image input, Read tool only) → `data/prepared/<video>/vocab.json` + `slides/*.png`.
   Guides selection; videos without slides get an empty vocab file. After the build, `slides.word_clips` cuts the
   author's pronunciation of each slide word from the video (`data/media/<video>/vocab/`): occurrences matching
   whole recognised words first (床 inside 起床 has a neutral tone), the most isolated one, re-recognised by
   Whisper (single syllables: a confident whole-word match). The module page shows them as "Words of the
   episode" (key / extra, ✓ = used in the module phrases) — a hint of what to notice, not a list to learn.
5. **Selection and enrichment** (`enrich.py`): `claude -p` (headless Claude Code, no API key) picks 8–12 phrases,
   fixes only obvious ASR errors, adds pinyin, ru/en translations, short notes, key words, situations for "how do
   you say it" cards, constructions and conversation context. If the CLI is unavailable — heuristic selection,
   the module is marked `draft` (needs agent review). Claude sees the top 120 candidates by score (useful everyday
   phrases often rank 50–150) plus up to 40 lower-ranked ones containing the author's key words, and is asked to
   cover as many key words as fits naturally.
5a. **Second wave** (`enrich.select_extras`, `pipeline.add_extras`): 5–6 extra phrases (up to 8 if more are
   genuinely important everyday phrases the core set missed; key slide words the core phrases don't use yet are
   a priority), verified like the core ones, stored as
   `selection.json → extra_items`, built as `module_items.tier = 2`. They open after the module's first finished
   pass (`study.ITEM_OPEN`, `unlock_extras`): shown on the module page under "More phrases from this video", marked
   met, Anki cards activated — repeat passes bring new material instead of only the same core phrases.
5b. **Third wave** (`enrich.select_extras(third=True)`, `pipeline.add_third`): everything useful the first two waves
   left, up to about one phrase per minute of video (10–20, no minimum), stored as `selection.json → third_items`,
   `module_items.tier = 3`. Opens after the second finished pass; listening and repeating only, **no Anki card unless
   the learner presses "to Anki"** (`expressions.anki_wanted`, card made at the next sync; `anki.WANTS_CARD`).
   For built modules: `cn extras --third 15,16` (writes selection.json only) → review → `cn remote sync --rebuild 15,16`.
6. **Boundary check** (`asr.refine_items`): every clip is recognised again and compared by syllables (toneless);
   a cut syllable widens the boundary, a neighbour's syllable that crept in narrows it. Similarity < 0.5 →
   re-check with ±1.5 s of context (guards against Whisper hallucinations on short clips); if still not heard,
   the clip is dropped (if ≥ N−3 remain). A stray sound (≤ 0.75 s) followed by a pause at the start is cut off
   (`drop_stray_head`; recognition alone doesn't notice it and may guess a missing first word, so a deeper cut must
   lose the first syllable). If Claude returned `trim_to`, the clip is first trimmed to that part
   by word timings. Finally `media.snap_to_speech` aligns the ends to the loudness envelope.
7. **Build** (`build.py`): expressions (deduplicated by characters), mp3 clips (loudnorm, fade, 0.3 s silent
   tail), jpg frames, words, module.
8. **Anki** (`anki.py`): note type "CNL Expression" (Listening card and, if there is a situation, a Situation
   card), deck `Chinese CI`, tags `cnl::mod::…`, `cnl::topic::…`, `cnl::src::…`. New cards are added
   **suspended** and activated when the user starts the module, so modules prepared in advance don't show up in
   Anki before the video. On the site, clip links carry a version
   (`config.media_url`), else browsers and Cloudflare keep playing a replaced clip. Media file names carry a content fingerprint (`cnl_<uid>_<md5[:6]>.mp3`).

## How the agent prepares material

1. Check the queue: `cn status`. Keep **2–4 unstarted modules** ready (≈ 1–2 weeks ahead).
2. `cn prepare --next 2` (≈ 3–5 min per video on a GPU).
3. Review the result:
   - `cn check` — errors must be fixed, warnings assessed;
   - in `selection.json` check: phrases are complete, translations natural, pinyin with correct polyphones,
     no near-duplicates, 3–5 situations for "how do you say it", 4–6 phrases for shadowing;
   - `[verify] … <-- check` lines in the log: the text may not match the audio → drop the phrase or fix the text.
4. Edits: edit `selection.json` (a phrase may be replaced by a candidate from `candidates.json`, keeping its
   `start/end/clip_start/clip_end`) → `cn build <video_id>` → `cn check`.
5. If the module was `draft` and everything is fixed — set `"needs_review": false` in `selection.json` and rebuild.
6. `cn anki sync` (if Anki is running) → `cn status --write`.

### Phrase selection rules

- Prefer: phrases useful in real life that one can say about oneself; questions and answers; constructions
  (我想…, …了, 在…, 有没有…, 太…了); high-frequency verbs and nouns.
- Avoid: fragments, lists, names, phrases that only make sense with the picture (unless there is a good
  situation), phrases longer than ~20 characters, duplicates of what is already learned (`expressions`).
- 0–3 new words per phrase. Known words come from `words` (imported from the learner's notes + past modules).

## Running the library and finding new sources

Starter source: **Zhangkai Chinese**, Level 1 series (EP01–EP14 + EP01 PLUS), auto-queued by a filter.
Study order = `videos.sort_key` (level × 1000 + episode).

Look for new sources when fewer than 4 videos remain in the queue. Criteria:
- comprehensible input: slow, simple speech, meaning clear from the visual context;
- natural native Putonghua, good sound;
- everyday topics (food, home, shopping, transport, work, time, weather, hobbies);
- gradual progression: Level 1 → Level 2 of the same author → other CI channels of the same level;
- don't take videos just because they are in Chinese; no songs, grammar lectures in English, long podcasts
  without visuals (for a beginner).

Adding: `cn add-channel <url> --filter "<series regex>"` or `cn add-video <url> --order <sort_key>`.
Unsuitable videos: status `skipped` (button in the library). Record the decision in the decision log below.

## Learning: data model

- **Module** (`modules`) ↔ one video (or several, `module_videos`).
- **Attempts** (`attempts`): mode `first | second | third | review`, steps (`attempt_steps`: watch, listen, shadow,
  build, anki, speak; time in seconds), self-rating (`unclear | partial | mostly | comfortable`), "understood by ear"
  marks per clip (`clip_checks`).
- **Phrase order** (`study.practice_order`): the first pass lists phrases in video order; on repeat passes listening
  and shadowing are shuffled (the learner shouldn't get used to the order), each step differently, stable within an
  attempt. Phrases opened since the last finished pass stay a separate block at the end, later they are mixed in.
- **Build the sentence** (`syntax.py`, step `build` of every pass after the first, optional, ≈ 5 min; table
  `order_checks`, a log): one word-order construction per pass: notice it in 2 met phrases → put the words of 4 met
  phrases in order (answer = the original clip) → say 3 new combinations of met words (`SAY`, hand-written; text answer
  only, no synthetic Chinese). A trial with 4 `TOPICS`: 的, … 在 place, place 有 …, place 的 thing. Topic: never practised
  first, then the one due soonest (2 days after a weak result, else 7). The pattern
  practised last is added to the conversation prompt for a week.
- **Shadowing** (`study.shadow_split`): 8 / 12 / 15 phrases in the first / second / later passes, the other open ones
  behind a button. The `shadow` marks from preparation only decide which come first (the learner found 5–8 too few).
- **Study time** (`study.day_minutes`): page timers of the steps + conversations + cards. Cards count by Anki's own
  review log (`anki_days`, filled by `anki.refresh_status` at every sync and by `cn remote anki`), because they are
  reviewed on the phone while the page timer shows seconds; the timer is used only for days Anki has no reviews for.
  One step counts for at most 90 min (`MAX_STEP`: a page left
  open). The phone must sync with AnkiWeb first. The step's suggested time is the average of the last 7 days with reviews.
- **Expression status:** `new` (not studied) → `introduced` (module started) → `learning` (has Anki reviews)
  → `familiar` (Anki interval ≥ 21 days). A card existing doesn't make an expression learned.
- **Recommendations** (`study.recommend`): continue what was started → repeat if "almost nothing understood" →
  conversation when due (2 sessions/week, after consolidation) → repeat "partly understood" → new module →
  third pass ≥ 4 days after "mostly understood" → prepare material.
- **Conversation practice** (`prompts.py`): a self-contained prompt from modules the user has consolidated;
  separates "understand confidently" (marked "understood" or has Anki reviews) from "only just met"; includes
  "what to review" from the previous session. Language follows the UI language; the learner's native language
  comes from `[learner] native_language`. Three stages by the number of expressions met (`prompts.stage`,
  `STAGE_LIMITS = (40, 100)`): 1 — guided phrase drill in the native language, Chinese only from the list
  (a beginner can't follow free Chinese); 2 — simple Chinese on known material, each sentence translated until
  the learner copes; 3 — free conversation in Chinese with hints.

- **Extras** (page `/extra`, one header tab): hub for everything optional, in three groups: Practice (conversation,
  which is also offered inside a module's Speak step and on the home page when due; reading; my phrases), In the
  background (listening), Reference (my vocabulary, grammar map). Practice gets cards, the rest compact rows.
- **Reading** (`reading.py`, page `/reading`; table `reading_checks`): recognise in writing what is already known by
  ear. Only expressions marked "understood" (latest check) or reviewed in Anki, and the words inside them; no pinyin
  until the answer, the answer is the original clip. ~10 cards per sitting: up to 7 words, then phrases whose words
  were already shown. About 30 % of the word cards show the word highlighted in a row with 1–2 other known words
  (`ROW_SHARE`; look-alikes sharing a character first). `reading_checks` is a log of answers (don't edit by hand); boxes and due dates are derived from
  it. Recognised = on two different days. A word card always plays the whole example
  phrase, never a clip of the single word (the learner's decision: cut-out words sound broken). Not in Anki, not in the weekly minutes, no reminders, no handwriting.
  Words need `words.unit` (1 = real word, 0 = segmentation chunk like 我会) and `card_*` (pinyin/meaning in context),
  filled by `cn words` (runs after `cn prepare`).
- **My vocabulary** (page `/vocab`): all met expressions with search and audio; not yet studied ones behind a switch.
- **Progress** (page `/progress`) shows only what the learner can do and did: words understood by ear (next goal from
  `reading.STEPS`), words recognised in writing (out of those), phrases firmly learned (Anki interval ≥ 21 days);
  then minutes, modules, conversations. Study material and reference pages belong to Extras.
- **Progress over time** (`trends.py`, `templates/_trends.html`, home page): minutes and words understood by ear per
  week, a calendar of active days with the current and best run, next and latest milestones. All derived from the
  history, nothing stored. The learner asked for it: visible progress (gamification) motivates them.
- **My phrases** (`myphrases.py`, pages `/phrases`, `/phrases/<block>`; tables `phrase_sets`, `my_phrases`): phrases
  the learner found outside the modules. A pasted table (hanzi / pinyin / translation, header rows skipped) is sorted
  by `claude -p` into logical blocks (existing or new, 3–12 related phrases each); the learner's own translation is
  kept verbatim, Claude fills the other language and fixes pinyin. Phrases and blocks carry the learner's own comments (`note`: constructions, tips; a 4th column or a comment glued after the translation is split off), shown on the block page and after the answer in practice. A block page has a flashcard run (translation →
  say it in Chinese, or Chinese → meaning; shuffled) that records `practiced_at`. Text only: no native audio exists
  for these phrases and no synthetic Chinese is used. Not part of the module workflow or the weekly minutes.
- **Grammar map** (`grammar.py`, page `/grammar`, linked from Extras): a fixed catalogue of ~55 A1–A2
  (+ a few B1) constructions following the Chinese Grammar Wiki; `expressions.grammar` holds the catalogue ids
  each expression demonstrates (tagged by `claude -p`). Shows how many examples of each construction the learner
  has met (module started) and how many wait in prepared modules. Not a grammar course: while the learner is a
  beginner it only collects evidence; later grammar is studied on these familiar examples. The page groups the
  constructions into thematic `BLOCKS`; each card has a short explanation, a model example and a pitfall
  (`cnlearn/grammar_notes.json`, written by `cn grammar --notes`) and the learner's phrases with the construction's
  words highlighted (`expressions.grammar_marks`, returned by the tagger). When adding a construction to `CATALOGUE`,
  put it into a block, run `cn grammar --notes`, re-tag with `cn grammar --force` (tags are not history, re-tagging
  is safe; on the hosted setup do it between two `cn remote sync` runs).
- **Picture schemes** (`schemes.py`, drawings in `templates/_schemes.html`): drawings inside a grammar map block that compare
  easily confused forms (first one: `#sch-where`, 上/下/旁边/里/外 and 有 vs 在). Added only when it compares 2–6 variants, the
  difference is visible in a drawing and the learner's phrases illustrate it — never a picture for a single word, and
  only at the learner's request. Phrases are matched by patterns among tagged expressions; matching phrases on the
  module page link to the scheme next to the translation. After changing app.css/app.js raise `?v=` in base.html.
- **Word cards** (`wordcards.py`, table `word_cards`, Anki note type "CNL Word", same deck): for single words the learner
  names as hard to catch by ear (up to 3–5 a week, only on request). The word is never cut out: the front plays 2–3 short
  native phrases sharing it ("which word repeats?"), the back shows the word and the phrases. Examples: met phrases
  first, then `data/word_examples.json` (agent picks clean short phrases from `data/transcripts`, adds pinyin and
  translations; clips are verified), then unmet ones; fewer than 2 → no card. Make the cards inside the sync
  (`cn remote sync --words …`), so the PC's DB isn't edited separately from the site's.
- **Background listening** (`listen.py`, page `/listen`): optional extra, not part of the workflow and not
  recorded anywhere. One looping MP3 per started module (the learner picks the track, listed in study order;
  a long all-in-one track was rejected): original clip → 2 s pause → English translation (offline Windows SAPI
  voice — the only synthetic speech, and never Chinese) → clip again; or Chinese only ×2. All three waves are in the track from the
  start, whether open in the module or not (the learner's decision: they listen after the module), in video order within each wave.
  Cached by a key of its inputs (`data/listen/m<module>_<mode>.mp3`). `cn remote sync` also builds the English-hint
  tracks of prepared, not yet started modules (`listen.prebuild`), so the site has them at once; the page still lists
  started modules only. The page lists the track's phrases,
  highlights the current one and seeks on click. A page left open while its track was rebuilt would play the new audio
  over the old list, so it compares the durations and reloads itself.

## Hosted copy (phone access)

`remote.py`. The dashboard also runs on a small server (`[server] role = "remote"`, systemd unit `cnlearn`,
uvicorn on 127.0.0.1:8770 behind Caddy (Let's Encrypt certificate) and a proxied Cloudflare AAAA record — the
server is IPv6-only, Cloudflare makes it reachable over IPv4; login with `[server] password`, an HMAC cookie).
The server is the **main copy of the progress**; the PC is the kitchen (Whisper, Claude, Anki). On the server
PC-only controls are hidden (Library actions, Anki buttons), phrases added under "My phrases" are marked
`pending` (sorted by Claude at the next sync), listening tracks without the Windows voice are stand-ins
(`*.nohint.mp3`) until the PC sends the real ones.

`cn remote sync` (PC; settings `[remote] host/path/url` in `config.local.toml`): media → maintenance on
(`data/MAINTENANCE`: pages say "syncing", forms are refused) → take the server's DB (backup first) → sort pending
phrases, Anki (switches on cards of modules started on the site, statuses, AnkiWeb — only if Anki is running),
listening tracks, optional `--prepare N` → send DB + new files → maintenance off. A content hash of the DB saved at
each sync detects edits on both sides; then sync stops until `--prefer` decides. After preparing or editing
modules on the PC, always finish with `cn remote sync`; after code changes, `cn remote deploy`. Between full syncs
`cn remote anki` (meant for a Windows scheduled task every 10 min, run with `pythonw`; log in
`%LOCALAPPDATA%\cnlearn\logs\remote-anki.log`) switches on the Anki cards of modules started on the site and
syncs AnkiWeb, without a maintenance window. The server's DB runs in WAL mode (its disk is slow: ~0.2 s per fsync);
`push_db` therefore writes through the SQLite backup API instead of replacing the file. `cn remote backup` (hourly Windows task "cnlearn remote backup", log
`remote-backup.log`) saves the server's DB and settings to `data/backups/server/`; recovery steps are in README. A sync
refuses to take an empty DB from a new server. The systemd unit sets
`TZ` from `[server] timezone` (`cn remote deploy --unit` rewrites it); requests slower than 1.5 s are logged as
`[slow]` in `journalctl -u cnlearn`. A share link `/guest/<[server] guest_key>` opens the site **view-only** for
someone else (cookie for 30 days, a banner on every page, every non-GET request except /login and /lang is
refused, `/speak` doesn't record a session); a new `guest_key` revokes old links, an empty one disables them. Simpler: `[server] guest_host` — a second DNS name (its own Caddy site
block and proxied AAAA record) on which the same app is always view-only for everyone, with no login link.

## Common problems

- **YouTube: "Sign in to confirm you're not a bot"** — a `cookies.txt` is needed (see README). The agent must not
  bypass the check by other means; ask the user to export cookies or download the video themselves
  (`cn add-local`).
- **Anki not running** — the pipeline doesn't fail; cards are synced later with `cn anki sync`.
- **A modal Anki dialog** (e.g. the first AnkiWeb sync) blocks AnkiConnect → timeouts; ask the user to close it.
- **CUDA** — DLLs come from the pip packages `nvidia-cublas-cu12`/`nvidia-cudnn-cu12` (`asr._cuda_dll_setup`).
  Without a GPU Whisper runs on CPU (slowly).
- **PyAV in faster-whisper** is incompatible with the current version — audio is decoded via ffmpeg
  (`media.decode_16k`).

## Decision log

- Stack: FastAPI + Jinja2 + vanilla JS, SQLite (journal_mode=DELETE so the DB can live in a synced folder such as
  Google Drive), venv and caches outside the project. One deck `Chinese CI`, one note type with two card types.
  Enrichment via `claude -p`.
- Card translations: primary and secondary language configurable (`[content] translation_primary/secondary`).
- First real modules showed fragments caused by pauses inside words → segmentation on jieba word boundaries,
  fragment penalties, strict prompt rules, re-selection.
- `trim_to`: Claude may trim a candidate to its complete part (sentences glued without a pause, e.g.
  "我来擦镜子这是窗户"); the clip is recomputed from word timings. With similarity < 0.5 a clip is re-checked
  with ±1.5 s of context (Whisper hallucinates "请不吝点赞…" on short clips). Numbers are compared as numbers
  (11 → 十一).
- Cut-off last syllables: Whisper puts the end of the last word 0.15–0.3 s before the sound fades, and the start
  of the first word 0.5–0.7 s too early (sometimes "hearing" phantom words in the silence). Fix:
  `media.snap_to_speech` aligns both ends to the loudness envelope; recognition is unreliable for the clip start,
  loudness takes priority.
- Endings still cut in Anki: players (Android, Bluetooth) drop the last fraction of a second of a short MP3, and
  phones didn't re-download a changed file with the same name. Fix: 0.3 s of silence at the end of each clip
  (`apad`), Anki media names with a content fingerprint, the old file deleted on replacement.
- Bilingual dashboard (RU/EN switch); repository and docs in English, personal settings in git-ignored
  `config.local.toml` / `CLAUDE.local.md`.
- Grammar map: implicit learning from input can miss structure (meaning is extracted from known words, word order
  and particles go unnoticed). Plan: input first, then systematise grammar on the learner's own familiar phrases,
  then practise transfer (conversation stage 3). The map collects the evidence from day one.
- Second wave of phrases: core selection covered only ~5–7% of a video's clauses and missed central everyday
  phrases (EP01: 洗脸, 躺在床上, 很渴) — partly because Claude saw only the top 45 candidates. Pool raised to 120;
  5–8 extra phrases per video open after the first pass, so the load grows with the learner's pace.
- Phone access: the dashboard is hosted on a small VPS (Caddy + proxied Cloudflare DNS) with a password;
  the server holds the progress, the PC does the heavy work and syncs the whole SQLite file (single user, so no
  merge logic — a hash detects the rare case of edits on both sides).
- Author's vocabulary slides: the episodes end with the author's own key-word tables — the best available signal of
  what the episode is meant to teach. Read from frames by Claude (no OCR dependency), used only to steer selection;
  cards still come from the native audio.
- Reading practice: speech stays ahead of writing, so characters are attached only to words already known by ear, in
  short optional sittings outside Anki (a new card type would have grown the daily queue). Character families
  (手机/手表/手套) are postponed until ~100+ phrases are known, and then only with words the learner knows.
- Third wave and segment borders: the learner noticed useful phrases being missed. Cause: with Whisper output without
  punctuation, 333 of 380 phrase borders of one video were ignored, giving ~55 glued candidates instead of ~500. The
  amount of material grows with each pass (≈10 → +7 → everything useful left) instead of a heavier first pass; the third
  wave stays out of Anki by default so the daily queue doesn't grow.
- Word order practice: the learner kept hearing 的 and place phrases without remembering the order (meaning is guessed
  from the words, the order goes unnoticed). So repeat passes got a short production step instead of more explanations;
  the first pass stays about meaning. Started 2026-12-30 with 的 and places only; after 2–3 modules decide with the
  learner (and `order_checks`) whether to add other constructions.
