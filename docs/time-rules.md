# Time-phrase rules

**Shared (Daniel + Aditya).** Every parser must produce exactly these ranges, and the expected Intents in `fixtures/questions/` follow them. The rules below are the ones the rules parser implements (`ml/breadcrumbs_ml/runtime/parser_rules.py`, built on the helpers in `ml/breadcrumbs_ml/training/time_phrases.py`). `ml/tests/test_parser_rules.py` and `ml/tests/test_time_phrases.py` check them, and the planted bugs `tests/mutants/01` and `02` break them.

## Decisions (from the proposal)

1. Timestamps are stored in UTC, and calendar phrases are resolved in the user's timezone. "Now" is always passed in rather than read from the clock inside the core, which keeps every test deterministic.
2. Time phrases follow written rules. "2 days ago" is one full local calendar day, "last week" is the previous Monday through Sunday, and every range includes its start and excludes its end.

Consequences:

- Day boundaries are local midnights computed with the timezone, never `now - N * 24h`. A day that crosses a DST change is 23 or 25 hours long.
- A range is `[start, end)`. An entry at exactly local midnight belongs to the day that starts there.
- Ranges that end at "now" exclude an entry at exactly now. Whole-day ranges such as "today" run to midnight, and the executor separately drops entries after now.

## Rules

All examples use now = **Tue 2026-11-03 10:00 `-06:00`**, tz `America/Chicago`. DST ended on Sun Nov 1 at 2:00, so dates before then are `-05:00`. Each example was produced by the rules parser.

### Days

| Phrase | Range | Example |
| --- | --- | --- |
| today | today 00:00 → tomorrow 00:00 | Nov 3 00:00 → Nov 4 00:00 |
| yesterday | yesterday 00:00 → today 00:00 | Nov 2 00:00 → Nov 3 00:00 |
| N days ago (N = 1–10, digits or words, "a day ago" = 1) | that one calendar day | 2 days ago: Nov 1 00:00 `-05:00` → Nov 2 00:00 `-06:00` (25 h) |
| on &lt;weekday&gt; / &lt;weekday&gt; | the most recent such day, today included | on Saturday: Oct 31 → Nov 1; on Monday: Nov 2 → Nov 3; on Tuesday: Nov 3 → Nov 4 |
| last &lt;weekday&gt; | as above, but a week back when that weekday is today | last Tuesday: Oct 27 → Oct 28; last Monday: Nov 2 → Nov 3 |
| on &lt;Month&gt; &lt;D&gt;, on M/D | that calendar day this year, or last year if it is still ahead | Oct 20 → Oct 21; Dec 5 → Dec 5, **2025** |

### Parts of a day

Morning is 05–12, afternoon 12–18, evening 18–24, and night 18–05 (next day).

| Phrase | Range | Example |
| --- | --- | --- |
| last night | yesterday 18:00 → today 05:00 | Nov 2 18:00 → Nov 3 05:00 |
| this morning / afternoon / evening | today's part; once it has started, it ends at now | this morning: Nov 3 05:00 → 10:00; this afternoon: Nov 3 12:00 → 18:00 (not started yet, so nothing can match) |
| tonight | today 18:00 → tomorrow 05:00 | Nov 3 18:00 → Nov 4 05:00 |
| yesterday morning / afternoon / evening / night | yesterday's part | yesterday morning: Nov 2 05:00 → 12:00 |
| &lt;weekday&gt; &lt;part&gt;, &lt;Month D&gt; &lt;part&gt; | that day's part | Saturday afternoon: Oct 31 12:00 → 18:00 |

### Weeks

| Phrase | Range | Example |
| --- | --- | --- |
| this week | this Monday 00:00 → now | Nov 2 00:00 → Nov 3 10:00 |
| last week | the previous Monday 00:00 → this Monday 00:00 | Oct 26 00:00 `-05:00` → Nov 2 00:00 `-06:00` |
| N weeks ago | the Monday–Sunday N weeks before this week | 2 weeks ago: Oct 19 → Oct 26 |
| the last N days / the past N days | today minus N days, 00:00 → now: the N calendar days before today plus today so far | the last 3 days: Oct 31 00:00 → Nov 3 10:00 |

### Months

| Phrase | Range | Example |
| --- | --- | --- |
| this month | the 1st 00:00 → now | Nov 1 00:00 → Nov 3 10:00 |
| earlier this month | the 1st 00:00 → today 00:00 | Nov 1 00:00 → Nov 3 00:00 |
| last month | the previous calendar month | Oct 1 00:00 `-05:00` → Nov 1 00:00 `-05:00` |
| in &lt;Month&gt; | that calendar month, this year if it has started, else last year | in September: Sep 1 → Oct 1; in December: Dec 1 2025 → Jan 1 2026 |

### How phrases are picked

- One time phrase per question. The parser checks the phrases in a fixed order (`_rules` in `parser_rules.py`: parts of a day, today and yesterday, N days ago, the last N days, weeks, months, then weekdays and calendar dates), and the first match wins.
- No time phrase means no time range: the whole history.
- "last 3 days" without "the" is not a time phrase today. The words stay in the question and are read as a topic.
