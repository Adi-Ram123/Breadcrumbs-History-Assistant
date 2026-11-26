"""Typed questions about a browsing history, with exact expected entries (PLAN.md, app schedule).

Two steps:
  specs  (CPU) pick targets and `now` per type and split, and fix the expected entry ids by rule.
  write  (GPU) a local LLM turns each spec into a natural question: Qwen for train, Llama for dev
         and test, so the reranker cannot learn one writer's habits.

Splits by `now`: train in the earlier months, dev and test in the later ones.

Types (expected entries):
  topic        a page, no constraint                     -> every visit of that page so far
  time_only    a time phrase, no topic                   -> every entry inside the phrase's range
  topic_time   a page and a phrase containing a visit    -> that page's visits inside the range
  kind         "what did I search" / "which page did I open" -> the searches with that query, or the page's visits
  site         a page named with its site                -> that page's visits
  order        "the last page on <site>" / "the first page I opened <day phrase>" -> that one entry
  frequency    a page visited at least 4 times           -> that page's visits
  vague        a page described without its title words  -> that page's visits
  no_answer    a page that is not in the history         -> nothing; the app should say so

usage:
  uv run python -m breadcrumbs_ml.training.build_questions specs --visits V.jsonl --research DIR --out data/questions/synth
  uv run python -m breadcrumbs_ml.training.build_questions write --dir data/questions/synth
"""

import argparse
import json
import random
import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from app.index.chunking import display_url
from app.index.urls import entry_id, normalize_url
from breadcrumbs_ml.training.stress_phrases import FIXED, WD, stress_phrases
from breadcrumbs_ml.training.time_phrases import phrases

TYPES = ["topic", "time_only", "topic_time", "kind", "site", "order", "frequency", "vague", "no_answer"]
TIME_TYPES = {"time_only", "topic_time", "order"}
TIME_ONLY_PHRASES = re.compile(r"^(today|yesterday|this |last night|yesterday |\d days ago|on [A-Z][a-z]+day)")
STOP = set("the a an of to in on for and or with by from at is are how what your my i you this that".split())

WRITERS = {
    "qwen": "ml/models/llm/qwen3-4b-instruct-2507-4bit",
    "llama": "mlx-community--Meta-Llama-3.1-8B-Instruct-4bit",
}


def site_name(url: str) -> str:
    host = display_url(url).split("/")[0]
    return host[4:] if host.startswith("www.") else host


def words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOP and len(w) > 2}


class History:
    def __init__(self, visits: list[dict], tz: str):
        self.tz, self.zone = tz, ZoneInfo(tz)
        self.e = []
        for v in visits:
            kind = "search" if v["query"] else "visit"
            ms = int(datetime.fromisoformat(v["visit_time"]).timestamp() * 1000)
            self.e.append({"id": entry_id(kind, v["url"], ms), "kind": kind, "url": v["url"], "title": v["title"],
                           "query": v["query"], "ms": ms, "page": normalize_url(v["url"]) if kind == "visit" else None})
        self.e.sort(key=lambda x: x["ms"])
        self.times = [x["ms"] for x in self.e]

    def before(self, now: datetime) -> list[dict]:
        return self.e[: bisect_right(self.times, int(now.timestamp() * 1000))]

    def local(self, ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000, self.zone)


def make_spec(rng, typ, hist: History, now: datetime, outside_pages) -> dict | None:
    H = hist.before(now)
    visits = [x for x in H if x["kind"] == "visit" and x["title"]]
    if len(visits) < 50:
        return None
    by_page = defaultdict(list)
    for x in visits:
        by_page[x["page"]].append(x)
    spec = {"type": typ, "now": now.isoformat(), "tz": hist.tz, "range": None}

    def page_spec(v, **kw):
        ids = [x["id"] for x in by_page[v["page"]]]
        return {**spec, "title": v["title"], "site": site_name(v["url"]), "expected_ids": ids, **kw}

    if typ in ("topic", "vague", "site"):
        v = rng.choice(visits[:-5])
        return page_spec(v)
    if typ == "frequency":
        often = [p for p, xs in by_page.items() if len(xs) >= 4]
        return page_spec(by_page[rng.choice(often)][-1]) if often else None
    if typ == "no_answer":
        seen = {x["page"] for x in visits}
        for _ in range(20):
            title, url = rng.choice(outside_pages)
            if normalize_url("https://" + url) not in seen:
                return {**spec, "title": title, "site": site_name("https://" + url), "expected_ids": []}
        return None
    ps = phrases(now, hist.tz)
    if typ == "topic_time":
        v = rng.choice([x for x in visits if now.timestamp() * 1000 - x["ms"] < 60 * 86400000])
        t = hist.local(v["ms"])
        cands = [p for p in ps if p.contains(t) and not p.text.startswith(("in the last", "this week"))]
        if not cands:
            return None
        p = rng.choice(cands)
        ids = [x["id"] for x in by_page[v["page"]] if p.contains(hist.local(x["ms"]))]
        return page_spec(v, phrase=p.text, range=[p.start.isoformat(), p.end.isoformat()], expected_ids=ids)
    if typ == "time_only":
        cands = [p for p in ps if TIME_ONLY_PHRASES.match(p.text)]
        rng.shuffle(cands)
        for p in cands:
            ids = [x["id"] for x in H if p.contains(hist.local(x["ms"]))]
            if ids:
                return {**spec, "phrase": p.text, "range": [p.start.isoformat(), p.end.isoformat()], "expected_ids": ids}
        return None
    if typ == "kind":
        searches = [x for x in H if x["kind"] == "search"]
        s = rng.choice(searches[-400:])
        if rng.random() < 0.5:
            ids = [x["id"] for x in searches if x["query"] == s["query"]]
            return {**spec, "kind": "search", "query": s["query"], "expected_ids": ids}
        i = H.index(s)
        nxt = next((x for x in H[i + 1 : i + 4] if x["kind"] == "visit" and x["title"]), None)
        if nxt is None:
            return None
        return page_spec(nxt, kind="visit", query=s["query"])
    if typ == "order":
        if rng.random() < 0.5:
            by_site = defaultdict(list)
            for x in visits:
                by_site[site_name(x["url"])].append(x)
            sites = [s for s, xs in by_site.items() if len({x["page"] for x in xs}) >= 2]
            if not sites:
                return None
            s = rng.choice(sites)
            last = by_site[s][-1]
            return {**spec, "order": "last", "site": s, "title": last["title"], "expected_ids": [last["id"]]}
        cands = [p for p in ps if p.text in ("this morning", "yesterday", "yesterday morning", "yesterday afternoon",
                                             "last night", "today") or p.text.startswith("on ")]
        rng.shuffle(cands)
        for p in cands:
            inside = [x for x in H if p.contains(hist.local(x["ms"]))]
            if inside:
                return {**spec, "order": "first", "phrase": p.text, "title": inside[0]["title"] or inside[0]["query"],
                        "range": [p.start.isoformat(), p.end.isoformat()], "expected_ids": [inside[0]["id"]]}
        return None
    raise ValueError(typ)


def specs_main(args) -> None:
    import pandas as pd

    rng = random.Random(args.seed)
    visits = [json.loads(line) for line in args.visits.read_text().splitlines() if line.strip()]
    hist = History(visits, args.tz)
    data = pd.read_parquet(args.research / "data" / "data.parquet", columns=["title", "url"])
    outside = list(zip(data.title.fillna(""), data.url))[:50000]
    zone = ZoneInfo(args.tz)
    if args.end is None:  # automatic split: last ~4 weeks test, the 4 weeks before dev, the rest train
        last = hist.local(hist.e[-1]["ms"]).replace(tzinfo=None)
        first = hist.local(hist.e[0]["ms"]).replace(tzinfo=None)
        args.end = last.isoformat()
        args.test_start = (last - timedelta(days=26)).isoformat()
        args.dev_start = (last - timedelta(days=56)).isoformat()
        args.train_start = (first + timedelta(days=14)).isoformat()
    windows = {"train": (args.train_start, args.dev_start), "dev": (args.dev_start, args.test_start),
               "test": (args.test_start, args.end)}
    print("windows", windows)
    counts = {"train": args.n_train, "dev": args.n_dev, "test": args.n_test}
    args.out.mkdir(parents=True, exist_ok=True)
    for split, (a, b) in windows.items():
        t0 = datetime.fromisoformat(a).replace(tzinfo=zone)
        t1 = datetime.fromisoformat(b).replace(tzinfo=zone)
        rows = []
        for typ in TYPES:
            made, tries = 0, 0
            while made < counts[split] and tries < counts[split] * 20:
                tries += 1
                now = t0 + timedelta(seconds=rng.uniform(0, (t1 - t0).total_seconds()))
                s = make_spec(rng, typ, hist, now, outside)
                if s is None or (typ != "no_answer" and not s["expected_ids"]):
                    continue
                s["id"] = f"{split}-{typ}-{made:04d}"
                s["split"] = split
                rows.append(s)
                made += 1
        (args.out / f"{split}.specs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        print(split, len(rows))


INSTR = {
    "topic": "Ask to find this page again. Describe what it was about; no time words.",
    "vague": "Ask to find this page again, describing it loosely in other words. Do not use any word from the title.",
    "site": "Ask to find this page again, and name the site by its name (the site is {site}).",
    "frequency": "Ask for the page you keep going back to (you have opened it many times); say that you open it often. Describe it briefly, no title copy.",
    "topic_time": "Ask to find this page again: say what it was about, and say when you saw it using exactly the phrase \"{phrase}\".",
    "time_only": "Ask what you looked at or opened {phrase}. Do not mention any topic. Use exactly the phrase \"{phrase}\".",
    "no_answer": "Ask to find this page again, as if you had seen it. Describe what it was about; no time words.",
}


def prompt_for(s: dict) -> str:
    typ = s["type"]
    if typ == "kind":
        if s["kind"] == "search":
            body = f"Earlier you searched Google for: {s['query']}\nAsk what you searched about this topic (say 'search'). Do not copy the search words exactly."
        else:
            body = (f"You searched Google for: {s['query']}\nthen opened the page: {s['title']}\n"
                    "Ask which page you opened about this topic (say 'page' or 'opened', not 'search').")
    elif typ == "order":
        if s["order"] == "last":
            body = f"Ask for the last (most recent) page you opened on the site {s['site']}. Do not describe its topic."
        else:
            body = f"Ask for the first page you opened {s['phrase']}. Use exactly the phrase \"{s['phrase']}\". No topic."
    else:
        page = f"Page title: {s.get('title', '')}\nSite: {s.get('site', '')}\n" if typ != "time_only" else ""
        body = page + INSTR[typ].format(**{k: s.get(k, "") for k in ("site", "phrase")})
    return ("You are a person asking an assistant about your own browsing history. "
            + body + "\nWrite one short (under 25 words), natural question in the first person (I, my): you are the one who browsed, "
            "so never say 'you' for the browsing. Reply with the question only.")


ASKS = re.compile(r"^(find|show|can|could|would|will|what|where|which|when|how|who|did|do|have|i'd|i would|i want|"
                  r"i need|i'm|i am|i was|i've|i have|i keep|i often|i'd love|help|look|pull|bring|take|open|get|remind|please|is|are|was|any|"
                  r"give|list|tell|search|locate|go)\b", re.I)
ASSISTANT_VISITED = re.compile(r"\b(did|have|had|were) you\b|\byou('ve|'re| have| were| mentioned| looked| opened|"
                               r" visited| searched| read| keep| saw)\b", re.I)
OFTEN = re.compile(r"\b(keep|kept|often|frequent\w*|always|a lot|regular\w*|many times|again and again|usually|"
                   r"most|constantly|repeatedly|habit\w*|daily|every)\b", re.I)
SITE_SKIP = {"www", "en", "m", "com", "org", "net", "edu", "gov", "co", "uk", "io", "de", "fr", "info"}


def site_names(site: str) -> set[str]:
    """Ways a person names a site: 'en.wikipedia.org' -> {'wikipedia'}; 'mapquest.com' -> {'mapquest'}."""
    return {p for p in site.lower().split(".") if p and p not in SITE_SKIP}


def accept(s: dict, q: str) -> bool:
    if not q or len(q) > 220:
        return False
    if not (q.rstrip().endswith("?") or ASKS.match(q.strip())):  # a question or a request, not a statement
        return False
    if ASSISTANT_VISITED.search(q):  # the asker visited the page, not the assistant
        return False
    if s.get("phrase") and s["type"] in TIME_TYPES and s["phrase"].lower() not in q.lower():
        return False
    if s["type"] == "vague" and len(words(q) & words(s.get("title", ""))) > 0:
        return False
    if s["type"] == "topic_time" and not (words(q.lower().replace(s.get("phrase", "").lower(), "")) & words(s.get("title", ""))):
        return False  # the topic must be there, not only the time
    if s["type"] == "site" and s.get("site") and not any(n in q.lower() for n in site_names(s["site"])):
        return False
    if s["type"] == "frequency" and not OFTEN.search(q):
        return False
    return True


# ---- held-out stress set (overfitting check): natural time wording, tighter labels ----------------
STRESS_TYPES = ["time_only", "order", "topic_time", "frequency"]
HINT_OVER = 8  # a time_only window with more entries than this gets a site hint, to narrow the answers
FIRST = re.compile(r"\b(first|earliest|start\w*|began|begin\w*|kick\w*|1st)\b", re.I)
LAST = re.compile(r"\b(last|latest|final|most recent|end\w*|newest)\b", re.I)


def stress_spec(rng, typ, hist: History, now: datetime) -> dict | None:
    H = hist.before(now)
    visits = [x for x in H if x["kind"] == "visit" and x["title"]]
    if len(visits) < 50:
        return None
    ps = stress_phrases(now, hist.tz)
    rng.shuffle(ps)
    spec = {"type": typ, "now": now.isoformat(), "tz": hist.tz, "stress": True}

    def with_phrase(p, **kw):
        return {**spec, "phrase_key": p.key, "meaning": p.meaning, "ways": list(p.ways), "cue": p.cue,
                "range": [p.start.isoformat(), p.end.isoformat()], **kw}

    inside = lambda p, xs: [x for x in xs if p.contains(hist.local(x["ms"]))]  # noqa: E731
    by_page = defaultdict(list)
    for x in visits:
        by_page[x["page"]].append(x)
    if typ == "time_only":
        for p in ps:
            win = inside(p, H)
            if not win:
                continue
            kw = {"window_ids": [x["id"] for x in win], "expected_ids": [x["id"] for x in win], "hint_site": None}
            if len(win) > HINT_OVER:
                by_site = defaultdict(list)
                for x in win:
                    if x["kind"] == "visit":
                        by_site[site_name(x["url"])].append(x)
                named = [s for s in by_site if site_names(s)]
                if named:
                    s = rng.choice(named)
                    kw.update(hint_site=s, expected_ids=[x["id"] for x in by_site[s]])
            return with_phrase(p, **kw)
        return None
    if typ == "order":
        for p in ps:
            win = [x for x in inside(p, H) if x["kind"] == "visit" and x["title"]]
            if win:
                o = rng.choice(["first", "last"])
                t = win[0] if o == "first" else win[-1]
                return with_phrase(p, order=o, title=t["title"], expected_ids=[t["id"]])
        return None
    if typ == "topic_time":
        recent = [x for x in visits if now.timestamp() * 1000 - x["ms"] < 21 * 86400000]
        if not recent:
            return None
        v = rng.choice(recent)
        cands = [p for p in ps if p.contains(hist.local(v["ms"]))]
        if not cands:
            return None
        p = cands[0]
        return with_phrase(p, title=v["title"], site=site_name(v["url"]),
                           expected_ids=[x["id"] for x in inside(p, by_page[v["page"]])])
    if typ == "frequency":
        often = [pg for pg, xs in by_page.items() if len(xs) >= 4]
        if not often:
            return None
        if rng.random() < 0.5:  # "the page I kept opening over the weekend": its visits in the window
            for p in ps:
                busy = [pg for pg in often if len(inside(p, by_page[pg])) >= 2]
                if busy:
                    pg = rng.choice(busy)
                    v = by_page[pg][-1]
                    return with_phrase(p, title=v["title"], site=site_name(v["url"]),
                                       expected_ids=[x["id"] for x in inside(p, by_page[pg])])
        v = by_page[rng.choice(often)][-1]
        return {**spec, "range": None, "title": v["title"], "site": site_name(v["url"]),
                "expected_ids": [x["id"] for x in by_page[v["page"]]]}
    raise ValueError(typ)


def stress_main(args) -> None:
    rng = random.Random(args.seed)
    visits = [json.loads(line) for line in args.visits.read_text().splitlines() if line.strip()]
    hist = History(visits, args.tz)
    zone = ZoneInfo(args.tz)
    t0 = datetime.fromisoformat(args.start).replace(tzinfo=zone)
    t1 = datetime.fromisoformat(args.end).replace(tzinfo=zone) if args.end else \
        hist.local(hist.e[-1]["ms"])
    rows = []
    for typ in STRESS_TYPES:
        made, tries = 0, 0
        while made < args.n and tries < args.n * 50:
            tries += 1
            now = t0 + timedelta(seconds=rng.uniform(0, (t1 - t0).total_seconds()))
            s = stress_spec(rng, typ, hist, now)
            if s is None or not s["expected_ids"]:
                continue
            s.update(id=f"stress-{typ}-{made:04d}", split="stress")
            rows.append(s)
            made += 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "stress.specs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print("stress window", t0.isoformat(), t1.isoformat(), len(rows), "specs", flush=True)


OPENERS = ["what", "which", "can you", "show me", "pull up", "remind me", "i need", "find", "any idea",
           "where's", "help me find", "do you know", "i'm trying to remember", "quick q:"]


def spoken_site(site: str) -> str:
    """'en.wikipedia.org' -> 'wikipedia', 'hopkinsmedicine.org' -> 'hopkinsmedicine'."""
    names = sorted(site_names(site), key=len, reverse=True)
    return names[0] if names else site


def stress_prompt(s: dict, attempt: int = 0) -> str:
    typ = s["type"]
    opener = OPENERS[(random.Random(s["id"]).randrange(len(OPENERS)) + attempt) % len(OPENERS)]
    when = ""
    if s.get("meaning"):
        way = s["ways"][attempt % len(s["ways"])]
        when = (f"The time: {s['meaning']}. Say it in your own casual words, something like \"{way}\" "
                "(vary it, no clock times). ")
    if typ == "time_only":
        body = "Ask what you were looking at or opened then. No topic."
        if s.get("hint_site"):
            body = f"Ask what you were looking at on {spoken_site(s['hint_site'])} then (name the site). No topic."
    elif typ == "order":
        body = (f"Ask for the {'first' if s['order'] == 'first' else 'last'} page you opened then "
                f"(say '{s['order']}' or a word like it). No topic.")
    elif typ == "topic_time":
        body = f"Page title: {s['title']}\nAsk to find this page again: say briefly what it was about, and when."
    else:
        body = (f"Page title: {s['title']}\nAsk for this page you kept going back to (say you opened it a lot"
                + (", in that time" if s.get("meaning") else "") + "). Describe it briefly, do not copy the title.")
    return ("You are a person quickly typing a question to an assistant about your own browsing history. "
            + when + body + "\nWrite like a real person typing fast: casual, lowercase is fine, short. Never use "
            "stock phrases like 'N days ago', 'yesterday afternoon', 'last night', 'this morning' or 'last week'. "
            f"Start with \"{opener}\". Do not add made-up details. One question, under 25 words, first person "
            "(I, my). Reply with the question only.")


MADE_UP = re.compile(r"\b(january|february|march|april|june|july|august|september|october|november|december|"
                     r"christmas|thanksgiving|halloween|\d+(st|nd|rd|th)|\d+ (hours?|minutes?|mins?)|"
                     r"(an?|few|couple( of)?) (hours?|minutes?)|hours? ago|tonight)\b", re.I)
WEEKDAY = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
GENERIC = words("page site thing stuff kept keep going back opened open looking look find pull remind need know "
                "which what where wihch times many lot again visited visit browsing history laptop help quick idea "
                "trying remember tell show one checking time")


def conflicts(s: dict, ql: str) -> bool:
    """The writer added time details that are not in the spec (a month, a holiday, 'two hours ago', a
    different day), so the label would no longer match the question."""
    if MADE_UP.search(ql):
        return True
    key = s.get("phrase_key") or ""
    day = key.split("_")[0] if key.split("_")[0] in {w.lower() for w in WD} else None
    named = {m.lower() for m in WEEKDAY.findall(ql)}
    if day and named - {day}:
        return True
    if not day and named and key != "weekend":
        if not (key == "night_before_last" and named == {s["meaning"].split("(")[-1].split()[0].lower()}):
            return True
    if "today" in ql and key != "earlier_today":
        return True
    if re.search(r"\byesterday|\byday\b", ql) and not key.startswith(("yesterday", "night_before")):
        return True
    if re.search(r"\bweeks?\b", ql) and key != "week_before_last":
        return True
    return False


def stress_accept(s: dict, q: str) -> bool:
    if not q or len(q) > 220:
        return False
    ql = q.lower()
    if not (q.rstrip().endswith("?") or ASKS.match(q.strip())) or ASSISTANT_VISITED.search(q):
        return False
    if any(re.search(f, ql) for f in FIXED) or conflicts(s, ql):
        return False
    if s.get("cue") and not re.search(s["cue"], ql):
        return False
    if s.get("hint_site") and not any(n in ql for n in site_names(s["hint_site"])):
        return False
    if s["type"] == "order" and not (FIRST if s["order"] == "first" else LAST).search(q):
        return False
    if s["type"] == "topic_time" and not words(ql) & words(s.get("title", "")):
        return False
    if s["type"] == "frequency" and not (OFTEN.search(q) and len(words(ql) - GENERIC - words(s.get("meaning", ""))) >= 2):
        return False  # says it was opened often, and says what about
    return True


def typo(rng, q: str) -> str:
    """Swap two neighbouring letters in one longer word (people type fast)."""
    ws = q.split(" ")
    idx = [i for i, w in enumerate(ws) if len(w) >= 5 and w.isalpha()]
    if not idx:
        return q
    i = rng.choice(idx)
    w = ws[i]
    j = rng.randrange(1, len(w) - 2)
    ws[i] = w[:j] + w[j + 1] + w[j] + w[j + 2 :]
    return " ".join(ws)


def write_main(args) -> None:
    from breadcrumbs_ml.runtime.llm_client import LocalLLMClient

    hub = Path(args.hf_home) / "hub"

    def model_path(name):
        p = Path(WRITERS[name])
        if p.exists():
            return p
        return next((hub / f"models--{WRITERS[name]}" / "snapshots").iterdir())

    for split in args.splits:
        writer = "qwen" if split == "train" else "llama"
        client = LocalLLMClient("live", model_path=model_path(writer), max_tokens=80)
        specs = [json.loads(line) for line in (args.dir / f"{split}.specs.jsonl").read_text().splitlines()]
        if args.types:
            specs = [s for s in specs if s["type"] in args.types]
        if args.limit:
            specs = specs[: args.limit]
        out, dropped = [], 0
        for i, s in enumerate(specs):
            q = None
            stress = s.get("stress", False)
            for attempt in range(4 if stress else 2):
                msg = stress_prompt(s, attempt) if stress else prompt_for(s)
                raw = client.complete([{"role": "user", "content": msg}], {"type": "string"})
                q = raw.strip().strip('"').split("\n")[0].strip()
                if (stress_accept if stress else accept)(s, q):
                    break
                q = None
            if q is not None and stress:
                trng = random.Random(s["id"])
                if trng.random() < 0.25:
                    q, s = typo(trng, q), {**s, "typo": True}
            if q is None:
                dropped += 1
                continue
            out.append({**s, "question": q, "writer": writer})
            if i % 200 == 0:
                print(split, i, len(specs), q, flush=True)
        name = f"{split}.limit{args.limit}.jsonl" if args.limit else f"{split}.jsonl"
        (args.dir / name).write_text("".join(json.dumps(r) + "\n" for r in out))
        print(f"{split}: {len(out)} questions written by {writer}, {dropped} dropped", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("specs")
    sp.add_argument("--visits", type=Path, required=True)
    sp.add_argument("--research", type=Path, required=True)
    sp.add_argument("--out", type=Path, required=True)
    sp.add_argument("--tz", default="America/Chicago")
    sp.add_argument("--train-start", default=None)
    sp.add_argument("--dev-start", default=None)
    sp.add_argument("--test-start", default=None)
    sp.add_argument("--end", default=None)
    sp.add_argument("--n-train", type=int, default=600)
    sp.add_argument("--n-dev", type=int, default=40)
    sp.add_argument("--n-test", type=int, default=80)
    sp.add_argument("--seed", type=int, default=0)
    wp = sub.add_parser("write")
    wp.add_argument("--dir", type=Path, required=True)
    wp.add_argument("--splits", nargs="+", default=["dev", "test", "train"])
    wp.add_argument("--types", nargs="+", help="write only these question types")
    wp.add_argument("--limit", type=int, default=0, help="write only this many per split, to a separate file (memory test)")
    wp.add_argument("--hf-home", default=os.environ.get("HF_HOME", str(Path.home() / ".cache" / "huggingface")))
    st = sub.add_parser("stress", help="specs for the held-out stress set (natural time wording)")
    st.add_argument("--visits", type=Path, required=True)
    st.add_argument("--out", type=Path, required=True)
    st.add_argument("--tz", default="America/Chicago")
    st.add_argument("--start", default="2026-10-01T00:00:00", help="questions asked after this (train ends Sep 30)")
    st.add_argument("--end", default=None)
    st.add_argument("--n", type=int, default=48, help="specs per type (some get dropped by the checks)")
    st.add_argument("--seed", type=int, default=20261127)
    args = ap.parse_args()
    {"specs": specs_main, "write": write_main, "stress": stress_main}[args.cmd](args)


if __name__ == "__main__":
    main()
