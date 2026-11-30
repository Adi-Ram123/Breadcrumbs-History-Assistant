# Demo day runbook

**Demo: Thursday Dec 3, 3:54 PM.** About 20 minutes. Daniel drives the laptop; Aditya speaks to the ML parts as they come up.

Work down this page in order. Each `- [ ]` is something to do; tick it off as you go. On the demo day, "yesterday" means **Wed Dec 2** and "this week" starts **Mon Nov 30**.

The one rule: **the backend must only ever receive history from the demo browser profile.** Any Chrome profile that has the extension loaded and a window open sends every page it visits to `localhost:8000`. If your normal profile is open while the demo backend runs, your real history goes into the demo database and can end up on the projector.

---

## 1. Once, before Dec 2

- [ ] Pull `main` and install:
  ```bash
  git pull
  uv sync --all-packages
  cd extension && bun install && bun run build && cd ..
  ```
  If `ml/models/` is empty on the demo laptop, also run `./scripts/download-models` (about 4.8 GB, so not on venue wifi).
- [ ] Cache MiniLM for the offline check (it downloads once, then works without wifi):
  ```bash
  ./scripts/demo-check
  ./scripts/demo-check --v5
  ```
  Both end with `FAIL` on one bar. That is expected; the README's "Results: held-back questions" section says which bar and why. Write down the two summary lines so you can recognise them on the day.
- [ ] **In your normal Chrome profile:** open `chrome://extensions` and switch Breadcrumbs **off**. Leave it off until the demo is over.
- [ ] Create the demo profile: profile icon → **Add** → **Continue without an account**. Name it `Breadcrumbs demo`. Don't sign into Chrome and don't turn on sync, so nothing from your real browser comes across.
- [ ] In the demo profile: `chrome://extensions` → **Developer mode** on → **Load unpacked** → pick `extension/dist/chrome-mv3`. Pin the Breadcrumbs icon to the toolbar.
- [ ] In the demo profile, hide the bookmarks bar (Cmd+Shift+B) and set the new tab page to blank, so nothing personal shows.

Don't open the side panel yet: the backend isn't running, so there's nothing to sync to.

## 2. Wed Dec 2: browse the "yesterday" session

Do this in the afternoon, with the backend running. While the backend is up, every page you open is saved **with its page text**. Pages saved by a later catch-up sync get only their title, which makes topic questions weaker.

- [ ] Start the demo backend in its own terminal and leave it running:
  ```bash
  DB_PATH=$PWD/data/demo-live.db PARSER=rules EMBEDDER=ml/models/retriever/snowflake-ft-first-stage-snowflake RERANKER=ml/models/reranker/ltr-v5 LLM_MODE=live HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run uvicorn app.main:app --app-dir backend
  ```
- [ ] Check it: `curl -s localhost:8000/health` shows `"parser":"rules"`, `"llm_mode":"live"` and `"embedder_version":"snowflake-ft-first-stage-snowflake"`.
- [ ] In the demo profile, browse this list. Stay on each page for a few seconds. Searches only count when they're Google searches (`google.com/search?q=...`).

  | # | Do this | Used by question |
  | --- | --- | --- |
  | 1 | Google `sourdough starter ratio`, then open the Wikipedia **Sourdough** article and one recipe result | 4 |
  | 2 | YouTube: watch two videos for at least 30 seconds each (a sourdough shaping video and any lecture) | 2 |
  | 3 | GitHub: open `github.com/asg017/sqlite-vec` and `github.com/fastapi/fastapi` | 3 |
  | 4 | Wikipedia: **Unix time** and **Daylight saving time** | spare |
  | 5 | Reddit: one r/Breadit thread | spare |
  | 6 | Google `how to cite a website APA` | 5 |
  | 7 | Google `escape pod code` (optional, for the second known failure in §5) | 7 |

- [ ] Open the side panel once so it syncs. `curl -s localhost:8000/health` should now show an `entry_count` of 15 or more.
- [ ] Back up the database so a mistake later can't cost you this session:
  ```bash
  cp data/demo-live.db data/demo-live-dec2.db
  ```
- [ ] Stop the backend (Ctrl+C). Close the demo profile window.

## 3. Thu Dec 3 morning: the "today" session and a rehearsal

- [ ] Start the backend again (same command as §2) **before** opening the demo profile.
- [ ] Before noon, in the demo profile, in this order:
  1. Open `apnews.com` first. This is the answer to "the first page I opened today".
  2. Google `uv python lockfile`. This becomes the last search.
  3. Watch one YouTube video. It must **not** appear in the "yesterday" answer.
  4. Open one more GitHub page, for example `github.com/astral-sh/uv`.
- [ ] Rehearse every question in §5 in order. Note what each answer says; Qwen's wording can change slightly between runs, but the rows can't.
- [ ] Time the terminal part once: `./scripts/demo-check --v5` and `./scripts/check-mutants 03`.
- [ ] Record the rehearsal with QuickTime (File → New Screen Recording). If the live demo breaks, this recording is the fallback.
- [ ] Leave the backend running if you can. If you stop it, browse nothing in the demo profile until it's back up.

## 4. 30 minutes before (about 3:20 PM)

- [ ] Laptop on power. **Do Not Disturb** on. Quit Slack, Messages, Mail and anything else that pops up notifications.
- [ ] Normal Chrome profile: still closed, or Breadcrumbs still switched off there.
- [ ] Backend running (§2 command). `curl -s localhost:8000/health` returns `"status":"ok"` and an `entry_count` of roughly 20–40.
- [ ] Warm up Qwen: ask one throwaway question in the panel ("What did I search yesterday?") so the model is loaded before the audience is watching.
- [ ] Demo profile: one window, one tab (blank), side panel open. If the panel text looks small on the projector, click in the panel and press Cmd + plus.
- [ ] Second terminal ready at the repo root, font at 18 pt or larger, scrollback cleared (`clear`).
- [ ] Have these open in a browser tab of the demo profile, in case they come up: the README's results section on GitHub, and `docs/time-rules.md`.
- [ ] Display mirrored or set to share the right screen. Check the panel is readable from the back of the room.

## 5. The demo, about 20 minutes

### 0:00 to 2:00, the pitch (either of you)

Breadcrumbs answers questions about your own browsing history and links every claim to the history entries behind it. Everything runs on this laptop: SQLite with sqlite-vec, a fine-tuned retriever and reranker, and a local Qwen model. No history leaves the machine.

### 2:00 to 9:00, the live panel (Daniel types, both explain)

Type each question exactly as written. For each one, point at three things in order: the **Searched** chips (how the question was read), the rows (shown before the sentence is written), then the answer and its cited rows.

| # | Question | The chips should show | The answer should be |
| --- | --- | --- | --- |
| 1 | What was the first page I opened today? | Pages · Thu, Dec 3 · all day · Oldest first | apnews.com |
| 2 | What did I watch on YouTube yesterday? | Pages · Wed, Dec 2 · all day · youtube.com | the two Dec 2 videos, not this morning's |
| 3 | What GitHub pages did I look at this week? | Pages · Mon, Nov 30, 12 AM – Thu, Dec 3, (now) · github.com | the repos from Dec 2 and Dec 3 |
| 4 | What did I search about sourdough yesterday? | Searches · Wed, Dec 2 · all day · "sourdough" | the `sourdough starter ratio` search |
| 5 | What was the last thing I searched? | Searches · Any time · Newest first | `uv python lockfile` |
| 6 | What did I look at on Sunday? | Pages · Sun, Nov 29 · all day | nothing: the profile didn't exist yet, so the panel shows its empty state instead of guessing |

Talking points while it runs:

- **Daniel:** the chips are the parsed question, so you can see what was searched before trusting the sentence. Time phrases resolve in your timezone with `[start, end)` ranges (`docs/time-rules.md`). The verifier drops any answer that cites a row the search didn't return, and the panel falls back to a plain template answer.
- **Aditya:** the rules parser turns the question into an intent; the fine-tuned Snowflake retriever and the cross-encoder plus LightGBM reranker order the rows; Qwen3-4B writes one sentence from those rows only.

### 9:00 to 12:00, where it fails (be upfront about it)

| # | Question | What goes wrong | Why |
| --- | --- | --- | --- |
| 7 | Show me my last 3 searches | the topic chip reads "3" and the order is Best match first, not Newest first | the parser reads a bare number as a topic; held-back question q020 ("my last two searches yesterday") fails the same way |
| 8 | Did I search anything about airpods? (only if it reproduced in rehearsal) | Qwen cites the `escape pod code` search | there is no relevance cutoff by default, so a topic question always gets the ten best candidates even when none is relevant (README, limitations) |

### 12:00 to 16:00, the checks (second terminal)

```bash
./scripts/demo-check --v5
```
Known seed history and recorded Qwen replies, scored stage by stage against the pass bars. It ends with `FAIL` on one bar. Say which one and why before it finishes, using the README's results section.

```bash
./scripts/check-mutants 03
```
Plants a known bug (a time range that includes its end) and shows the test suite catching it. Six planted bugs, all caught.

### 16:00 to 20:00, questions

Who answers what:

| Topic | Who | Where the answer is |
| --- | --- | --- |
| Extension, sync, live capture, side panel | Daniel | `extension/`, `extension/CLAUDE.md` |
| Executor, delete, verifier, API | Daniel | `backend/`, `backend/CLAUDE.md` |
| Eval harness and pass bars | Daniel | `eval/`, README results section |
| Parser and time rules | Aditya | `ml/breadcrumbs_ml/runtime/parser_rules.py`, `docs/time-rules.md` |
| Retriever, reranker, training data, research | Aditya | `ml/`, `ml/research/`, the Hugging Face model card |
| Answer writer and Qwen | Aditya | `ml/breadcrumbs_ml/runtime/answer_writer.py` |
| What stays on the machine | either | CLAUDE.md invariants 5 and 9 |

## 6. If something goes wrong

| Problem | Do this |
| --- | --- |
| Panel says it can't reach the backend | The backend stopped. Restart it with the §2 command; the panel shows the command too. |
| Answers are slow, or Qwen errors | Restart the backend with `LLM_MODE=off`. The rows are unchanged and the panel shows the template answer. Say so out loud. |
| A real page from your own history shows up | Stop the backend, `cp data/demo-live-dec2.db data/demo-live.db`, check the normal profile's extension is off, restart. You lose the Dec 3 morning pages but keep Dec 2. |
| No wifi in the room | Nothing changes: the backend runs offline with the command above, and `demo-check` uses cached models. |
| The laptop or the panel won't cooperate | Play the rehearsal recording, then run `./scripts/demo-check --v5` live. |

Don't delete `demo-live.db` to "start fresh" on the day. The extension remembers how far it synced, so a new empty database only gets pages visited after that point, and those come in without their page text.

## 7. After the demo

- [ ] Stop the backend (Ctrl+C).
- [ ] Turn Breadcrumbs back on in your normal profile, if you want it.
- [ ] Delete the demo databases if you don't need them: `rm data/demo-live.db data/demo-live-dec2.db`.
- [ ] Remove the `Breadcrumbs demo` Chrome profile if you're done with it.
