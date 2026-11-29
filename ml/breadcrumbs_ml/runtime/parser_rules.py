"""Rule-based question parser. Implements app.ports.Parser; follows docs/time-rules.md.

Never reads the clock: every range is resolved from the `now` and `tz` arguments. The ranges are the
same ones the training questions use (breadcrumbs_ml.training.time_phrases): local calendar days,
[start, end), "last week" = previous Monday-Sunday, parts of the day morning 05-12, afternoon 12-18,
evening 18-24, night 18-05.

What it pulls out of a question, in this order (each match is removed before the next step):
  time   today / yesterday / tonight / last night / this morning, N days ago, (in) the last N days,
         this / last week, N weeks ago, this / last month, in <Month>, (on) [last] <Weekday> [part],
         (on) <Month> <D> [part], (on) M/D
  site   a known site name (reddit, youtube, canvas, google docs, ...) or a domain, when the question
         says "on/from/at <site>" or "<site> page/video/doc/post/chat"; the executor filters on it exactly.
         A bare "video(s)" with no site and no topic ("the last video I watched") means YouTube
  order  last/latest/newest -> recent, first/earliest/oldest -> oldest, the most/often/keep going back
         -> frequent
  kind   searched/googled/looked up -> search; opened/visited/watched/read/page -> visit; both or
         neither -> any

The words left after dropping filler are the topic. When only generic nouns are left ("thing",
"page", "video"), there is no topic: the filters and the order decide the answer. When a topic is
left, recent/oldest go back to relevance, because the reranker reads "last"/"first" in the question
itself and a pure time sort would ignore the topic.
"""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.schemas.intent import Intent, TimeRange
from breadcrumbs_ml.training.time_phrases import MONTHS, WEEKDAYS, _at, _month_start, _next_month

NUM = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
       "nine": 9, "ten": 10}
PARTS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (18, 24), "night": (18, 29)}  # 29 = 05 next day
WD = "|".join(w.lower() for w in WEEKDAYS)
MON = "|".join(f"{m[:3].lower()}(?:{m[3:].lower()})?" for m in MONTHS)
N = r"(\d+|a|one|two|three|four|five|six|seven|eight|nine|ten)"
PART = r"(?: (morning|afternoon|evening|night))?"

# site aliases: name in the question -> host fragment the executor matches
SITES = {
    "google docs?": "docs.google.com", "google drive": "drive.google.com", "gmail": "mail.google.com",
    "google sheets?": "docs.google.com", "youtube": "youtube.com", "reddit": "reddit.com",
    "github": "github.com", "canvas": "instructure.com", "netflix": "netflix.com", "spotify": "spotify.com",
    "amazon": "amazon.", "wikipedia": "wikipedia.org", "stack ?overflow": "stackoverflow.com",
    "linkedin": "linkedin.com", "twitter": "twitter.com", "chatgpt": "chatgpt.com", "claude": "claude.ai",
    "outlook": "outlook.", "onedrive": "onedrive.live.com",
}
SITE_NAME = "|".join(SITES) + r"|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|edu|io|ai|dev|app|co|gov|tv)"
SELF_NAMED = r"google docs?|google drive|google sheets?|gmail"  # names that are already nouns ("my last Google Doc")
SITE_NOUN = r"(?:page|pages|video|videos|doc|docs|post|posts|chat|chats|thread|threads|link|links|site|tab)"

ORDER = [
    ("frequent", r"\b(?:the most|most often|most visited|most times|(?:keep|kept) (?:going|coming) back(?: to)?|often)\b"),
    ("recent", r"\b(?:last|latest|newest|most recent(?:ly)?|recently)\b"),
    ("oldest", r"\b(?:first|earliest|oldest)\b"),
]
SEARCH = r"\b(?:search(?:ed|es|ing)?|googl(?:e|ed|ing)|look(?:ed|ing)? up|quer(?:y|ies))\b"
VISIT = r"\b(?:visit(?:ed|s)?|open(?:ed|s)?|watch(?:ed|ing)?|read|page|pages|look(?:ed|ing)? at|went to|been to)\b"
FILLER = set("""
what which who whom where when how was were is are be been being the a an i i'd i'm im me my mine did do
does done have has had that this these those it its about on in at from for of to with by again ever any
anything something some someone can could would you tell find please like there doing up out
""".split())
DEFAULT_VIDEO_SITE = SITES["youtube"]
GENERIC = set("thing things page pages video videos site sites website websites link links one stuff entry entries "
              "tab tabs search searches result results".split())


def _num(s: str) -> int:
    return int(s) if s.isdigit() else NUM[s]


class RulesParser:
    name = "rules"

    def parse(self, question: str, now: datetime, tz: str) -> Intent:
        zone = ZoneInfo(tz)
        text = " " + re.sub(r"\s+", " ", question.lower().replace("’", "'")).strip(" ?.!") + " "
        text = re.sub(r"\b(?:show|give) me\b", " ", text)
        time_range, text = self._time(text, now, zone)
        site, text = self._site(text)
        order = "relevance"
        for name, pat in ORDER:
            if re.search(pat, text):
                order = name
                text = re.sub(pat, " ", text)
                break
        has_search = bool(re.search(SEARCH, text))
        has_visit = bool(re.search(VISIT, text))
        kind = "search" if has_search and not has_visit else "visit" if has_visit and not has_search else "any"
        text = re.sub(SEARCH, " ", text)
        text = re.sub(VISIT, " ", text)
        words = [w for w in re.findall(r"[a-z0-9][a-z0-9'+#.-]*", text) if w not in FILLER]
        topic = " ".join(words) if any(w not in GENERIC for w in words) else None
        if site is None and topic is None and any(w in ("video", "videos") for w in words):
            site = DEFAULT_VIDEO_SITE
        if topic and order in ("recent", "oldest"):
            order = "relevance"
        return Intent(kind=kind, time_range=time_range, topic=topic, site=site, order=order)

    # ---- time ----

    def _time(self, text: str, now: datetime, zone: ZoneInfo) -> tuple[TimeRange | None, str]:
        today = now.astimezone(zone).date()
        for pat, fn in self._rules(today, now, zone):
            m = re.search(pat, text)
            if m:
                start, end = fn(m)
                rest = text[: m.start()] + " " + text[m.end():]
                return TimeRange(start=start.astimezone(zone), end=end.astimezone(zone)), rest
        return None, text

    def _rules(self, today: date, now: datetime, zone: ZoneInfo):
        day = lambda d: (_at(d, zone), _at(d + timedelta(days=1), zone))  # noqa: E731

        def part(d: date, p: str | None, clip: bool = False):
            if not p:
                return day(d)
            a, b = PARTS[p]
            start, end = _at(d, zone, a), _at(d + timedelta(days=b // 24), zone, b % 24)
            return (start, min(end, now)) if clip and start < now else (start, end)

        def weekday(m):
            idx = WEEKDAYS.index(m.group(2).capitalize())
            back = (today.weekday() - idx) % 7
            if back == 0 and (m.group(1) == "last" or (m.group(3) and part(today, m.group(3))[0] > now)):
                back = 7  # "last Saturday", or "Saturday afternoon" asked on Saturday morning
            return part(today - timedelta(days=back), m.group(3))

        def calendar(month: int, dd: int, p: str | None):
            d = date(today.year, month, dd)
            if d > today:
                d = d.replace(year=today.year - 1)
            return part(d, p)

        def month_name(s: str) -> int:
            return next(i for i, m in enumerate(MONTHS, 1) if m.lower().startswith(s[:3]))

        def in_month(m):
            mo = month_name(m.group(1))
            year = today.year if mo <= today.month else today.year - 1
            start = date(year, mo, 1)
            return _at(start, zone), _at(_next_month(start), zone)

        monday = today - timedelta(days=today.weekday())
        this_month = _month_start(today)
        last_month = _month_start(this_month - timedelta(days=1))
        y = today - timedelta(days=1)
        return [
            (r"\b(?:the )?last night\b", lambda m: (_at(y, zone, 18), _at(today, zone, 5))),
            (r"\btonight\b", lambda m: part(today, "night")),
            (r"\b(?:this|today) (morning|afternoon|evening)\b", lambda m: part(today, m.group(1), clip=True)),
            (r"\byesterday" + PART + r"\b", lambda m: part(y, m.group(1))),
            (r"\btoday\b", lambda m: day(today)),
            (r"\b" + N + r" days? ago\b", lambda m: day(today - timedelta(days=_num(m.group(1))))),
            (r"\b(?:in |over |during )?the (?:last|past) " + N + r" days\b",
             lambda m: (_at(today - timedelta(days=_num(m.group(1))), zone), now)),
            (r"\bthis week\b", lambda m: (_at(monday, zone), now)),
            (r"\blast week\b", lambda m: (_at(monday - timedelta(days=7), zone), _at(monday, zone))),
            (r"\b" + N + r" weeks? ago\b", lambda m: (
                _at(monday - timedelta(days=7 * _num(m.group(1))), zone),
                _at(monday - timedelta(days=7 * _num(m.group(1)) - 7), zone))),
            (r"\bearlier this month\b", lambda m: (_at(this_month, zone), _at(today, zone))),
            (r"\bthis month\b", lambda m: (_at(this_month, zone), now)),
            (r"\blast month\b", lambda m: (_at(last_month, zone), _at(this_month, zone))),
            (r"\b(?:on |from )?(?:(last|this) )?(" + WD + r")" + PART + r"\b", weekday),
            (r"\b(?:on |from )?(" + MON + r")\.? (\d{1,2})(?:st|nd|rd|th)?" + PART + r"\b",
             lambda m: calendar(month_name(m.group(1)), int(m.group(2)), m.group(3))),
            (r"\b(?:on |from )?(\d{1,2})/(\d{1,2})\b", lambda m: calendar(int(m.group(1)), int(m.group(2)), None)),
            (r"\b(?:in|during) (" + MON + r")\b", in_month),
        ]

    # ---- site ----

    def _site(self, text: str) -> tuple[str | None, str]:
        for pat in (r"\b(?:on|from|at|in) (" + SITE_NAME + r")\b", r"\b(" + SITE_NAME + r") " + SITE_NOUN + r"\b",
                    r"\b(" + SELF_NAMED + r")\b"):
            m = re.search(pat, text)
            if m:
                name = m.group(1)
                host = next((h for alias, h in SITES.items() if re.fullmatch(alias, name)), name)
                return host, text[: m.start()] + " " + text[m.end(1):]  # a following noun stays (generic)
        return None, text
