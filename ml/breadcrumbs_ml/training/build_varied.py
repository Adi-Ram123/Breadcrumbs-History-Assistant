"""Varied-wording TRAINING questions (Qwen only; Llama stays the dev/test writer).

The original train questions use the fixed phrase list (training.time_phrases) and a handful of templates,
which the stand-in resolver and the LTR head then learn by heart. This writer:
  - draws new specs from the TRAIN months only (same split rule as build_questions, a different seed);
  - tells the writer the time span by its meaning (dates, weekday, how many days back), never by a list
    phrase, and rejects any question that contains a fixed-list phrase with the same range;
  - asks for natural, varied wording of order ("newest", "the one before I logged off"), frequency, site
    (brand name, not only the domain) and kind ("googled", "typed into the search bar");
  - samples (temperature 0.8) and adds a random style cue per question, so phrasings do not collapse.

time_only specs may carry a narrow target (`narrow`): a part of the day inside a whole-day window, or a site.
expected_ids stays the whole window; entries that also meet the narrow target get the top graded label.

usage:
  uv run python -m breadcrumbs_ml.training.build_varied specs --out data/questions/varied [--per-type 380]
  uv run python -m breadcrumbs_ml.training.build_varied write --dir data/questions/varied
"""

import argparse
import json
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from breadcrumbs_ml.training.build_questions import (ASKS, ASSISTANT_VISITED, TYPES, History, make_spec, site_name,
                                                      site_names, words)
from breadcrumbs_ml.training.time_phrases import phrases

QWEN = "ml/models/llm/qwen3-4b-instruct-2507-4bit"
PARTS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (18, 24)}
WHOLE_DAY = re.compile(r"^(today|yesterday|\d days ago|on [A-Z][a-z]+day|last [A-Z][a-z]+day|on [A-Z][a-z]+ \d+)$")

STYLES = [
    "casual and short", "polite and complete", "terse, like a search box (but still a question or request)",
    "lowercase, texting style", "start with a bit of context about why you need it", "put the time reference first",
    "put the time reference at the end", "a little unsure, as if you half remember", "a direct command",
    "with a filler like 'hmm' or 'ok so'",
]
TIME_CUE = re.compile(
    r"\b(today|tonight|yesterday|morning|afternoon|evening|night|noon|midnight|day|days|week|weeks|weekend|month|"
    r"months|ago|earlier|recent\w*|past|previous|before|since|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday|january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|"
    r"apr|jun|jul|aug|sep|sept|oct|nov|dec|\d{1,2}(st|nd|rd|th)?)\b", re.I)


def _fmt_day(d) -> str:
    return f"{d:%A}, {d:%B} {d.day}"


def describe_span(start: datetime, end: datetime, now: datetime, tz: str) -> str:
    """The meaning of [start, end) in plain facts, so the writer can phrase it in its own words."""
    z = ZoneInfo(tz)
    s, e, n = start.astimezone(z), end.astimezone(z), now.astimezone(z)
    today = n.date()
    back = (today - s.date()).days
    rel = {0: "today", 1: "yesterday"}.get(back, f"{back} days before today")
    one_day = s.hour == 0 and s.minute == 0 and (e - s) <= timedelta(hours=25) and (e.date() - s.date()).days == 1
    if one_day and e.hour == 0:
        return f"the whole day of {_fmt_day(s)} ({rel})"
    if s.date() == (e - timedelta(seconds=1)).date() or (e - s) <= timedelta(hours=12):
        to = "now" if abs((e - n).total_seconds()) < 60 else f"{e:%-I %p}".replace(" 12 AM", " midnight")
        return f"{_fmt_day(s)} ({rel}), from {s:%-I %p} to {to}"
    if s.day == 1 and s.hour == 0 and e.day == 1 and (e - s).days in range(28, 32):
        return f"the whole calendar month of {s:%B} {s.year}"
    if abs((e - n).total_seconds()) < 60:
        return f"from {_fmt_day(s)} ({rel}) until now"
    if s.weekday() == 0 and (e - s).days == 7:
        return f"the calendar week from Monday, {s:%B} {s.day} to Sunday, {(e - timedelta(days=1)):%B} {(e - timedelta(days=1)).day}"
    return f"from {_fmt_day(s)} to {_fmt_day(e - timedelta(seconds=1))}"


def forbidden_phrases(rng_start: datetime, rng_end: datetime, now: datetime, tz: str) -> list[str]:
    """The fixed-list phrases (with their 'on ' variants) that mean exactly this range."""
    out = set()
    for p in phrases(now, tz):
        if p.start == rng_start and p.end == rng_end:
            out.add(p.text.lower())
            if p.text.startswith("on "):
                out.add(p.text[3:].lower())
    return sorted(out, key=len, reverse=True)


def add_narrow(rng: random.Random, s: dict, hist: History) -> dict | None:
    """time_only: always a narrow target with few answers (the stress set accepts about one): a part of the day
    (whole-day windows only), a site, or one clock hour ("around 9 pm"). Its entry ids go in `narrow_ids`;
    specs where no narrow target leaves 1-4 answers are dropped."""
    if s["type"] != "time_only":
        return s
    z = hist.zone
    start, end = (datetime.fromisoformat(x) for x in s["range"])
    ids = set(s["expected_ids"])
    inside = [x for x in hist.e if x["id"] in ids]
    opts = []
    if WHOLE_DAY.match(s["phrase"]):
        day = start.astimezone(z).date()
        for name, (a, b) in PARTS.items():
            ps = datetime.combine(day, datetime.min.time(), z) + timedelta(hours=a)
            pe = min(datetime.combine(day, datetime.min.time(), z) + timedelta(hours=b), end.astimezone(z))
            got = [x["id"] for x in inside if ps.timestamp() * 1000 <= x["ms"] < pe.timestamp() * 1000]
            opts.append(({"part": name, "range": [ps.isoformat(), pe.isoformat()]}, got))
    for st in sorted({site_name(x["url"]) for x in inside if x["kind"] == "visit"} - {"google.com"}):
        opts.append(({"site": st}, [x["id"] for x in inside if site_name(x["url"]) == st]))
    for h in sorted({hist.local(x["ms"]).replace(minute=0, second=0, microsecond=0) for x in inside}):
        got = [x["id"] for x in inside if h.timestamp() * 1000 <= x["ms"] < (h + timedelta(hours=1)).timestamp() * 1000]
        opts.append(({"hour": f"{h:%-I %p}", "range": [h.isoformat(), (h + timedelta(hours=1)).isoformat()]}, got))
    opts = [(n, got) for n, got in opts if 1 <= len(got) <= 4 and len(got) < len(inside)]
    if not opts:
        return None
    kind = rng.choice(sorted({next(iter(n)) for n, _ in opts}))  # part / site / hour equally often
    n, got = rng.choice([o for o in opts if next(iter(o[0])) == kind])
    return {**s, "narrow": n, "narrow_ids": got}


def specs_main(args) -> None:
    rng = random.Random(args.seed)
    visits = [json.loads(line) for line in args.visits.read_text().splitlines() if line.strip()]
    hist = History(visits, args.tz)
    import pandas as pd

    data = pd.read_parquet(args.research / "data" / "data.parquet", columns=["title", "url"])
    outside = list(zip(data.title.fillna(""), data.url))[50000:100000]  # not the slice build_questions used
    zone = ZoneInfo(args.tz)
    # The train months of the original split (its train specs span July 1 - Sep 30; dev starts Oct 1).
    t0 = datetime.fromisoformat(args.start).replace(tzinfo=zone)
    t1 = datetime.fromisoformat(args.end).replace(tzinfo=zone)
    print("train window", t0, t1)
    rows = []
    for typ in TYPES:
        made, tries = 0, 0
        while made < args.per_type and tries < args.per_type * 20:
            tries += 1
            now = t0 + timedelta(seconds=rng.uniform(0, (t1 - t0).total_seconds()))
            s = make_spec(rng, typ, hist, now, outside)
            if s is None or (typ != "no_answer" and not s["expected_ids"]):
                continue
            s = add_narrow(rng, s, hist)
            if s is None:
                continue
            if typ == "order" and s.get("range") and rng.random() < 0.5:  # time-window order: first or last, 50/50
                lo, hi = (datetime.fromisoformat(x).timestamp() * 1000 for x in s["range"])
                win = [x for x in hist.before(now) if lo <= x["ms"] < hi]
                if not win:
                    continue
                s = {**s, "order": "last", "expected_ids": [win[-1]["id"]], "title": win[-1]["title"] or win[-1]["query"]}
            s["id"] = f"varied-{typ}-{made:04d}"
            s["split"] = "train"
            timed = typ in ("time_only", "topic_time") or (typ == "order" and bool(s.get("range")))
            s["style"] = rng.choice(STYLES if timed else [x for x in STYLES if "time reference" not in x])
            # order / frequency / kind: half the specs also ban the template keywords
            s["ban_keywords"] = rng.random() < 0.5
            s["site_by_name"] = rng.random() < 0.6
            rows.append(s)
            made += 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "train.specs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print("specs", len(rows))


NARROW_PARTS = {"night": (0, 5), "morning": (5, 12), "afternoon": (12, 18), "evening": (18, 24)}


def narrow_specs_main(args) -> None:
    """One-page time questions (owner, 21:05): a day + its part of the day + a hint (site or loose topic) -> the
    page's visits in that part of that day (usually one); and "the first page I opened <day> <part>"."""
    rng = random.Random(args.seed + 1)
    hist = History([json.loads(x) for x in args.visits.read_text().splitlines() if x.strip()], args.tz)
    z = hist.zone
    t0 = datetime.fromisoformat(args.start).replace(tzinfo=z)
    t1 = datetime.fromisoformat(args.end).replace(tzinfo=z)
    rows, made = [], {"time_only": 0, "order": 0}
    want = {"time_only": args.n_narrow, "order": args.n_narrow // 3}
    tries = 0
    while any(made[t] < want[t] for t in want) and tries < 50000:
        tries += 1
        now = t0 + timedelta(seconds=rng.uniform(0, (t1 - t0).total_seconds()))
        H = hist.before(now)
        back = rng.choice([0, 1, 1, 2, 2, 3, 4, 5, 6, 7, 9, 11, 13])
        day = now.astimezone(z).date() - timedelta(days=back)
        d0 = datetime.combine(day, datetime.min.time(), z)
        d1 = min(d0 + timedelta(days=1), now)
        part, (a, b) = rng.choice(list(NARROW_PARTS.items()))
        p0, p1 = d0 + timedelta(hours=a), min(d0 + timedelta(hours=b), d1)
        ms = lambda t: t.timestamp() * 1000  # noqa: E731
        day_e = [x for x in H if ms(d0) <= x["ms"] < ms(d1)]
        part_e = [x for x in day_e if ms(p0) <= x["ms"] < ms(p1)]
        if len(part_e) < 2 or len(day_e) < 5:
            continue
        typ = "order" if made["order"] < want["order"] and rng.random() < 0.3 else "time_only"
        if made[typ] >= want[typ]:
            continue
        base = {"type": typ, "now": now.isoformat(), "tz": args.tz, "range": [d0.isoformat(), d1.isoformat()],
                "phrase": "", "split": "train", "part": part, "part_range": [p0.isoformat(), p1.isoformat()],
                "style": rng.choice(STYLES), "ban_keywords": rng.random() < 0.5, "site_by_name": True}
        if typ == "order":
            o = rng.choice(["first", "last"])
            t = part_e[0] if o == "first" else part_e[-1]
            s = {**base, "order": o, "range": [p0.isoformat(), p1.isoformat()], "expected_ids": [t["id"]],
                 "title": t["title"] or t["query"]}
        else:
            visits = [x for x in part_e if x["kind"] == "visit" and x["title"]]
            if not visits:
                continue
            v = rng.choice(visits)
            ids = [x["id"] for x in part_e if x["kind"] == "visit" and x["page"] == v["page"]]
            hint = "site" if rng.random() < 0.5 else "topic"
            s = {**base, "expected_ids": [x["id"] for x in day_e], "narrow": {"part": part, "hint": hint},
                 "narrow_ids": ids, "title": v["title"], "site": site_name(v["url"])}
        s["id"] = f"narrow-{typ}-{made[typ]:04d}"
        made[typ] += 1
        rows.append(s)
    (args.out / "train.narrow.specs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print("narrow specs", made)


def _time_block(s: dict, now: datetime) -> tuple[str, list[str]]:
    start, end = (datetime.fromisoformat(x) for x in s["range"])
    ban = forbidden_phrases(start, end, now, s["tz"])
    when = describe_span(start, end, now, s["tz"])
    z = ZoneInfo(s["tz"])
    txt = (f"Right now it is {now.astimezone(z):%A, %B %-d, %-I:%M %p}. The time you mean is {when}. "
           "Refer to that time the way a real person would, in your own words (relative or calendar wording, "
           "your choice), so that it still clearly means that time.")
    if ban:
        txt += " Do NOT use these exact phrases: " + "; ".join(f'"{b}"' for b in ban) + "."
    return txt, ban


def prompt_for(s: dict) -> tuple[str, list[str]]:
    typ, now = s["type"], datetime.fromisoformat(s["now"])
    ban: list[str] = []
    page = f"Page title: {s.get('title', '')}\nSite: {s.get('site', '')}\n"
    if s.get("part_range"):  # one-page narrow time question (narrow_specs_main)
        tb, ban = _time_block({**s, "range": s["range"] if typ == "time_only" else s["range"]}, now)
        if typ == "order":
            body = (f"Ask for the very {s['order']} page you opened in the {s['part']} of that day. No topic. " + tb)
            if s["ban_keywords"]:
                body += " Do not use the words " + ("'first' or 'earliest'." if s["order"] == "first" else "'last' or 'latest'.")
        else:
            hint = (f"It was on {s['site']} (name it the way people say it)." if s["narrow"]["hint"] == "site" else
                    f"The page was titled \"{s['title']}\": describe what it was about loosely, in other words, without copying the title.")
            body = (f"Ask for one specific page you opened in the {s['part']} of that day. {hint} " + tb +
                    f" Say that it was in the {s['part']}, in your own words.")
    elif typ == "time_only":
        tb, ban = _time_block(s, now)
        body = "Ask what you looked at or opened at that time. Do not name any topic. " + tb
        nar = s.get("narrow") or {}
        if "part" in nar:
            body += f" Also say it was in the {nar['part']} (in your own words)."
        elif "hour" in nar:
            body += f" Also say it was around {nar['hour']} (in your own words)."
        elif "site" in nar:
            nm = sorted(site_names(nar["site"]))[:1]
            body += f" Also say it was on {nar['site']}" + (f" (you may call it {nm[0]})" if nm else "") + "."
    elif typ == "topic_time":
        tb, ban = _time_block(s, now)
        body = page + "Ask to find this page again: say what it was about (in your own words) and when you saw it. " + tb
    elif typ == "order":
        if s["order"] == "last" and not s.get("range"):
            body = (f"Ask for the most recent page you opened on the site {s['site']}. Do not describe its topic. "
                    "Say 'most recent' in a natural way of your own.")
            if s["ban_keywords"]:
                body += " Do not use the words 'last' or 'latest'."
            if s["site_by_name"]:
                body += " Name the site the way people say it, not necessarily the full domain."
        else:
            tb, ban = _time_block(s, now)
            body = f"Ask for the very {s['order']} page you opened at that time. No topic. " + tb
            if s["ban_keywords"]:
                body += " Do not use the words " + ("'first' or 'earliest'." if s["order"] == "first" else "'last' or 'latest'.")
    elif typ == "frequency":
        body = page + "Ask for this page, saying you open it often. Describe it briefly in your own words, no title copy."
        if s["ban_keywords"]:
            body += " Do not use the phrases 'keep going back', 'keep coming back', 'most often' or 'frequently'."
    elif typ == "site":
        body = page + "Ask to find this page again and mention which site it was on."
        if s["site_by_name"]:
            body += " Name the site the way people say it out loud (a brand name), not the domain."
    elif typ == "kind":
        if s["kind"] == "search":
            body = (f"Earlier you searched the web for: {s['query']}\nAsk what you searched for about this topic. "
                    "Do not copy the search words exactly.")
            if s["ban_keywords"]:
                body += " Say it without the words 'search' or 'searched' (for example googled, typed in, looked up, asked)."
        else:
            body = (f"You searched the web for: {s['query']}\nthen opened the page: {s['title']}\n"
                    "Ask which page you ended up opening after that search, in your own words.")
    elif typ == "vague":
        body = page + "Ask to find this page again, describing it loosely in other words. Do not use any word from the title."
    else:  # topic, no_answer
        body = page + "Ask to find this page again, as if you half remember it. Describe what it was about in your own words; no time words."
    style = s.get("style", "casual and short")
    return ("You are a person asking an assistant about your own browsing history. " + body +
            f"\nWrite one natural question or request (under 30 words) in the first person. Style: {style}. "
            "You are the one who browsed, so never say 'you' for the browsing. Reply with the question only."), ban


def accept(s: dict, q: str, ban: list[str]) -> str | None:
    """None if the question is acceptable, else the reason it is not."""
    if not q or len(q) > 240:
        return "length"
    ql = q.lower()
    if not (q.rstrip().endswith("?") or ASKS.match(q.strip()) or re.match(r"^(hmm|ok|okay|so|hey|um|uh)\b", ql)):
        return "not a question"
    if ASSISTANT_VISITED.search(q):
        return "you-browsed"
    for b in ban:
        if re.search(rf"\b{re.escape(b)}\b", ql):
            return "fixed phrase"
    if s["type"] in ("time_only", "topic_time") or (s["type"] == "order" and s.get("range")):
        if not TIME_CUE.search(q):
            return "no time cue"
    if s["type"] == "vague" and words(q) & words(s.get("title", "")):
        return "title word"
    if s["type"] == "topic_time":
        rest = TIME_CUE.sub(" ", ql)
        if not words(rest) & words(s.get("title", "")) and len(words(rest)) < 3:
            return "no topic"
    if s["type"] in ("topic", "no_answer", "frequency", "site", "vague") and len(words(q)) < 2:
        return "no topic"
    if s.get("ban_keywords"):
        bad = {"order": r"\b(last|latest|first|earliest)\b", "frequency": r"keep (going|coming) back|most often|\bfrequently\b",
               "kind": r"\bsearch(ed)?\b" if s.get("kind") == "search" else r"$^"}.get(s["type"])
        if bad and re.search(bad, ql):
            return "keyword"
    return None


def write_main(args) -> None:
    from mlx_lm import generate, load
    from mlx_lm.sample_utils import make_sampler

    model, tok = load(QWEN)
    sampler = make_sampler(temp=args.temp, top_p=0.95)
    specs = [json.loads(line) for line in (args.dir / f"{args.name}.specs.jsonl").read_text().splitlines()]
    if args.limit:
        specs = specs[: args.limit]
    out, reasons = [], {}
    name = f"{args.name}.limit{args.limit}.jsonl" if args.limit else f"{args.name}.jsonl"
    with (args.dir / name).open("w") as f:
        for i, s in enumerate(specs):
            p, ban = prompt_for(s)
            prompt = tok.apply_chat_template([{"role": "user", "content": p}], add_generation_prompt=True, tokenize=False)
            q = None
            for _ in range(3):
                raw = generate(model, tok, prompt=prompt, max_tokens=80, sampler=sampler, verbose=False)
                q = raw.strip().strip('"').split("\n")[0].strip().strip('"')
                why = accept(s, q, ban)
                if why is None:
                    break
                reasons[why] = reasons.get(why, 0) + 1
                q = None
            if q is None:
                continue
            row = {**s, "question": q, "writer": "qwen-varied"}
            out.append(row)
            f.write(json.dumps(row) + "\n")
            f.flush()
            if i % 100 == 0:
                print(i, len(specs), s["type"], "|", q, flush=True)
    print(f"{len(out)} of {len(specs)} written; rejected attempts: {reasons}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("specs")
    sp.add_argument("--visits", type=Path, default=Path("data/private/synth/visits.jsonl"))
    sp.add_argument("--research", type=Path, required=True)
    sp.add_argument("--out", type=Path, required=True)
    sp.add_argument("--tz", default="America/Chicago")
    sp.add_argument("--per-type", type=int, default=380)
    sp.add_argument("--start", default="2026-07-01T00:00:00")
    sp.add_argument("--end", default="2026-10-01T00:00:00")
    sp.add_argument("--seed", type=int, default=7)
    sp.add_argument("--narrow", action="store_true", help="write the one-page narrow time specs instead")
    sp.add_argument("--n-narrow", type=int, default=450)
    wp = sub.add_parser("write")
    wp.add_argument("--dir", type=Path, required=True)
    wp.add_argument("--limit", type=int, default=0)
    wp.add_argument("--temp", type=float, default=0.8)
    wp.add_argument("--name", default="train", help="<name>.specs.jsonl -> <name>.jsonl")
    args = ap.parse_args()
    if args.cmd == "specs":
        narrow_specs_main(args) if args.narrow else specs_main(args)
    else:
        write_main(args)


if __name__ == "__main__":
    main()
