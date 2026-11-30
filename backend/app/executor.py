"""Intent -> matching entries. Our code, not the LLM, decides which entries come back.

1. SQL filter on kind and the half-open time range [start, end).
2. If there is a topic, rank candidates by their best chunk's cosine similarity
   and drop anything below MIN_TOPIC_SCORE.
3. Order (relevance or recent) and cut to the limit.

With a reranker (RERANKER in backend/.env) and a topic, step 2 becomes two stages:
the first stage keeps the top `rerank_k` entries by cosine plus the `rerank_recent`
newest entries, and the reranker orders them using the question, the page and its
history facts. MIN_TOPIC_SCORE does not apply then; the reranker decides.
"""

import json
import sqlite3
from datetime import datetime, time, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import sqlite_vec

from app.index.store import entry_doc_id
from app.ports import Embedder, RerankCandidate, Reranker, embed_query, part_bounds
from app.schemas.api import Result
from app.schemas.intent import Intent

# Starting value; tune on the dev set and record the change in docs/decisions/.
MIN_TOPIC_SCORE = 0.3


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _topic_scores(conn: sqlite3.Connection, doc_ids: set[str], topic: str, embedder: Embedder) -> dict[str, float]:
    qvec = sqlite_vec.serialize_float32(embed_query(embedder, [topic])[0])
    rows = conn.execute(
        "select c.doc_id, min(vec_distance_cosine(v.embedding, ?)) as dist "
        "from chunks c join vec_chunks v on v.chunk_id = c.chunk_id "
        "where c.doc_id in (select value from json_each(?)) group by c.doc_id",
        (qvec, json.dumps(sorted(doc_ids))),
    )
    return {r["doc_id"]: 1.0 - r["dist"] for r in rows}


# A visit counts as "opened from a search" when a search entry came this soon before it.
FROM_SEARCH_WINDOW_MS = 10 * 60 * 1000


# Entries of the same page (or the same search query) with gaps under this are one run: Chrome logs several
# visits per Google results page, often within a second, and a quick back-and-forth is still one visit.
RUN_GAP_MS = 10 * 60 * 1000


def _run_key(r: sqlite3.Row) -> tuple[str, str]:
    if r["kind"] == "visit" and r["page_id"]:
        return ("p", r["page_id"])
    return ("s", r["query"] or r["url"])


def _count_runs(times: list[int]) -> int:
    times = sorted(times)
    return sum(1 for i, t in enumerate(times) if i == 0 or t - times[i - 1] >= RUN_GAP_MS)


def _history_facts(conn: sqlite3.Connection, rows: list[sqlite3.Row], now_ms: int) -> dict[str, tuple[int, bool]]:
    """entry id -> (visit_count, from_search), counting only entries up to `now_ms`. visit_count is the number of
    runs (see RUN_GAP_MS), not raw entries."""
    out = {}
    for r in rows:
        if r["kind"] == "visit" and r["page_id"]:
            times = [t for (t,) in conn.execute(
                "select visit_time_ms from entries where page_id = ? and visit_time_ms <= ?", (r["page_id"], now_ms)
            )]
            (prior,) = conn.execute(
                "select count(*) from entries where kind = 'search' and visit_time_ms <= ? and visit_time_ms >= ?",
                (r["visit_time_ms"], r["visit_time_ms"] - FROM_SEARCH_WINDOW_MS),
            ).fetchone()
            out[r["id"]] = (max(_count_runs(times), 1), prior > 0)
        else:
            times = [t for (t,) in conn.execute(
                "select visit_time_ms from entries where kind = 'search' and query = ? and visit_time_ms <= ?",
                (r["query"], now_ms),
            )]
            out[r["id"]] = (max(_count_runs(times), 1), False)
    return out


def _run_ids(rows: list[sqlite3.Row]) -> dict[str, tuple]:
    """entry id -> (run key, run index) over `rows`."""
    by_key: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in rows:
        by_key.setdefault(_run_key(r), []).append(r)
    out = {}
    for key, group in by_key.items():
        group.sort(key=lambda r: r["visit_time_ms"])
        run = 0
        for i, r in enumerate(group):
            if i and r["visit_time_ms"] - group[i - 1]["visit_time_ms"] >= RUN_GAP_MS:
                run += 1
            out[r["id"]] = (key, run)
    return out


def _collapse_runs(scored: list, rows: list[sqlite3.Row]) -> list:
    """Keep the first (best-placed) entry of each run, so one burst fills one row, not ten."""
    runs, seen, out = _run_ids(rows), set(), []
    for rs in scored:
        run = runs[rs[0]["id"]]
        if run not in seen:
            seen.add(run)
            out.append(rs)
    return out


def site_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def site_matches(url: str, site: str) -> bool:
    """The parser's site names a whole domain ("reddit.com" matches old.reddit.com, not notreddit.com) or, ending
    in ".", a name with any TLD ("amazon." matches amazon.co.uk, not notamazon.com). Never a raw substring:
    "x.com" must not match dropbox.com."""
    host = "." + site_of(url)
    return ("." + site) in host if site.endswith(".") else host.endswith("." + site)


def order_facts(
    conn: sqlite3.Connection, visit_time_ms: int, url: str, kind: str, now_ms: int, zone: ZoneInfo
) -> tuple[int, bool | None, int, int, int]:
    """(day_rank, latest_on_site, day_left, part_rank, part_left) for an entry at `visit_time_ms`, counting
    entries up to `now_ms`.

    day_rank: 1 + the entries earlier on the same local calendar day. The entry itself need not be
    stored (training builds shifted copies), so it counts entries strictly before it.
    latest_on_site: visits only; False when a later visit to the same site (www. ignored) exists by now.
    day_left / part_left: entries after it, up to now, on its day / in its part of the day (ports.PARTS).
    part_rank: 1 + the entries earlier in its part of the day.
    """
    local = datetime.fromtimestamp(visit_time_ms / 1000, zone)
    day0 = datetime.combine(local.date(), time(0), zone)
    day_start = _ms(day0)
    a, b = part_bounds(local.hour)
    part_start = _ms(day0.replace(hour=a))
    part_end = _ms(datetime.combine(local.date() + timedelta(days=1), time(0), zone) if b == 24 else day0.replace(hour=b))
    day_end = _ms(datetime.combine(local.date() + timedelta(days=1), time(0), zone))

    def count(lo: int, hi: int) -> int:  # entries with lo <= t < hi
        return conn.execute("select count(*) from entries where visit_time_ms >= ? and visit_time_ms < ?", (lo, hi)).fetchone()[0]

    before = count(day_start, visit_time_ms)
    cap = now_ms + 1
    day_left = count(visit_time_ms + 1, min(day_end, cap))
    part_rank = count(part_start, visit_time_ms) + 1
    part_left = count(visit_time_ms + 1, min(part_end, cap))
    latest = None
    if kind == "visit":
        host = site_of(url)
        (later,) = conn.execute(
            "select count(*) from entries where kind = 'visit' and visit_time_ms > ? and visit_time_ms <= ? "
            "and (instr(url || '/', '://' || ? || '/') > 0 or instr(url || '/', '://www.' || ? || '/') > 0)",
            (visit_time_ms, now_ms, host, host),
        ).fetchone()
        latest = later == 0
    return before + 1, latest, day_left, part_rank, part_left


def _spread(rs: list[sqlite3.Row], m: int) -> list[sqlite3.Row]:
    """`m` entries evenly spaced in time order (m >= 2 includes the first and the last); m = 1: the newest."""
    n = len(rs)
    if m >= n:
        return rs
    if m == 1:
        return rs[-1:]
    return [rs[i] for i in sorted({round(j * (n - 1) / (m - 1)) for j in range(m)})]


def time_coverage(
    rows: list[sqlite3.Row], now: datetime, tz: str, days: int, per_day: int, far_days: int = 0, far_per_day: int = 0
) -> list[sqlite3.Row]:
    """The same for every question: `per_day` entries spread evenly through each of the last `days` local days
    (day 0 = today), then `far_per_day` per day out to `far_days`, so a time question's answer (a part of a day,
    "the first page that day") can reach the rerank pool without a parser."""
    horizon = max(days if per_day > 0 else 0, far_days if far_per_day > 0 else 0)
    if horizon <= 0:
        return []
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    by_day: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        back = (today - datetime.fromtimestamp(r["visit_time_ms"] / 1000, zone).date()).days
        if 0 <= back < horizon:
            by_day.setdefault(back, []).append(r)
    out: list[sqlite3.Row] = []
    for back in sorted(by_day):
        m = per_day if back < days else far_per_day
        if m > 0:
            out += _spread(sorted(by_day[back], key=lambda r: r["visit_time_ms"]), m)
    return out


def _grams(s: str, n: int = 3) -> set[str]:
    s = "".join(ch for ch in s.lower() if ch.isalnum())
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def host_similarity(question: str, host: str) -> float:
    """Share of the host name's character trigrams (last label, e.g. the TLD, dropped) found in the question."""
    name = host.rsplit(".", 1)[0] if "." in host else host
    h = _grams(name)
    return len(h & _grams(question)) / len(h) if h else 0.0


def host_expansion(
    rows: list[sqlite3.Row], by_meaning: list[sqlite3.Row], question: str, top: int, per_host: int,
    sim_hosts: int = 3, min_sim: float = 0.5,
) -> list[sqlite3.Row]:
    """The same for every question: the `per_host` newest visits of each site among the `top` entries by meaning,
    and of the `sim_hosts` sites whose names best match the question's characters (similarity >= min_sim).
    Lets "the last page I opened on <site>" reach the pool when that page itself does not match by meaning."""
    if top <= 0 or per_host <= 0:
        return []
    by_host: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        if r["kind"] == "visit":
            by_host.setdefault(site_of(r["url"]), []).append(r)
    hosts: list[str] = []
    for r in by_meaning[:top]:
        h = site_of(r["url"])
        if r["kind"] == "visit" and h not in hosts:
            hosts.append(h)
    sims = sorted(((host_similarity(question, h), h) for h in by_host), reverse=True)[:sim_hosts]
    hosts += [h for v, h in sims if v >= min_sim and h not in hosts]
    out: list[sqlite3.Row] = []
    for h in hosts:
        out += sorted(by_host[h], key=lambda r: r["visit_time_ms"])[-per_host:]
    return out


ASKED_SPREAD = 10  # entries spread through the parsed range (first and last included), like time_coverage's days
ASKED_SITE = 5  # newest entries on the parsed site


def asked_coverage(rows: list[sqlite3.Row], by_meaning: list[sqlite3.Row], intent: Intent | None) -> list[sqlite3.Row]:
    """Pool additions from what the parser read: a spread of the parsed time range (always its first and last
    entry) and the newest entries on the parsed site, plus the best by meaning inside each. Adds, never removes."""
    if intent is None:
        return []
    out: list[sqlite3.Row] = []
    if intent.time_range is not None:
        a, b = _ms(intent.time_range.start), _ms(intent.time_range.end)
        inside = sorted((r for r in rows if a <= r["visit_time_ms"] < b), key=lambda r: r["visit_time_ms"])
        out += _spread(inside, ASKED_SPREAD) + [r for r in by_meaning if a <= r["visit_time_ms"] < b][:ASKED_SPREAD]
    if intent.site:
        on = [r for r in rows if site_matches(r["url"], intent.site)]
        out += sorted(on, key=lambda r: r["visit_time_ms"], reverse=True)[:ASKED_SITE] + \
            [r for r in by_meaning if site_matches(r["url"], intent.site)][:ASKED_SITE]
    return out


def asked_facts(conn: sqlite3.Connection, r: sqlite3.Row, intent: Intent | None, now_ms: int) -> dict:
    """RerankCandidate's parser facts for one entry (see ports.RerankCandidate)."""
    if intent is None:
        return {}
    out: dict = {}
    t = r["visit_time_ms"]
    if intent.time_range is not None:
        a, b = _ms(intent.time_range.start), _ms(intent.time_range.end)
        out["in_range"] = a <= t < b
        if out["in_range"]:
            count = lambda lo, hi: conn.execute(  # noqa: E731
                "select count(*) from entries where visit_time_ms >= ? and visit_time_ms < ?", (lo, hi)).fetchone()[0]
            out["range_rank"] = count(a, t) + 1
            out["range_left"] = count(t + 1, min(b, now_ms + 1))
    if intent.site:
        out["site_match"] = site_matches(r["url"], intent.site)
    if intent.kind != "any":
        out["kind_match"] = r["kind"] == intent.kind
    return out


def _rerank(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    scores: dict[str, float],
    question: str,
    reranker: Reranker,
    now: datetime,
    tz: str,
    k: int,
    recent: int,
    cover_days: int = 0,
    cover_per_day: int = 0,
    cover_far_days: int = 0,
    cover_far_per_day: int = 0,
    host_top: int = 0,
    host_per: int = 0,
    intent: Intent | None = None,
) -> list[tuple[sqlite3.Row, float]]:
    by_meaning = sorted(rows, key=lambda r: (scores.get(entry_doc_id(r), -1.0), r["visit_time_ms"]), reverse=True)
    by_time = sorted(rows, key=lambda r: r["visit_time_ms"], reverse=True)
    extra = time_coverage(rows, now, tz, cover_days, cover_per_day, cover_far_days, cover_far_per_day)
    extra += host_expansion(rows, by_meaning, question, host_top, host_per)
    extra += asked_coverage(rows, by_meaning, intent)
    pool, seen = [], set()
    for r in by_meaning[:k] + by_time[:recent] + extra:
        if r["id"] not in seen:
            seen.add(r["id"])
            pool.append(r)
    facts = _history_facts(conn, pool, _ms(now))
    zone = ZoneInfo(tz)
    order = {r["id"]: order_facts(conn, r["visit_time_ms"], r["url"], r["kind"], _ms(now), zone) for r in pool}
    candidates = [
        RerankCandidate(
            id=r["id"],
            kind=r["kind"],
            title=r["title"] or "",
            url=r["url"],
            query=r["query"],
            visit_time_ms=r["visit_time_ms"],
            visit_count=facts[r["id"]][0],
            from_search=facts[r["id"]][1],
            first_stage_score=scores.get(entry_doc_id(r)),
            day_rank=order[r["id"]][0],
            latest_on_site=order[r["id"]][1],
            day_left=order[r["id"]][2],
            part_rank=order[r["id"]][3],
            part_left=order[r["id"]][4],
            **asked_facts(conn, r, intent, _ms(now)),
        )
        for r in pool
    ]
    rerank_scores = reranker.score(question, candidates, now, tz)
    return list(zip(pool, rerank_scores, strict=True))


def execute(
    conn: sqlite3.Connection,
    intent: Intent,
    embedder: Embedder,
    tz: str,
    *,
    default_limit: int = 10,
    reranker: Reranker | None = None,
    now: datetime | None = None,
    question: str | None = None,
    rerank_k: int = 50,
    rerank_recent: int = 20,
    rerank_cover_days: int = 0,
    rerank_cover_per_day: int = 0,
    rerank_cover_far_days: int = 0,
    rerank_cover_far_per_day: int = 0,
    rerank_host_top: int = 0,
    rerank_host_per: int = 0,
) -> list[Result]:
    """`now` is required with a reranker (history features are relative to it); it is never read here.

    With a reranker, `rerank_cover_*` add generic time coverage to the pool (entries spread through each recent
    local day, the same for every question; see time_coverage), and `rerank_host_*` the newest visits of the sites
    found by meaning or named in the question (host_expansion)."""
    # with a reranker the parser's time / site / kind are soft: they add candidates and facts (asked_coverage,
    # asked_facts) and the reranker weighs them, so a misread phrase cannot remove the answer. Without a topic
    # (or a reranker) they stay exact filters and the order decides.
    soft = bool(intent.topic) and reranker is not None
    if intent.time_range is not None:
        # an asked time with no history at all cannot hold the answer: say nothing, don't rank other days
        start, end = _ms(intent.time_range.start), _ms(intent.time_range.end)
        if now is not None:
            end = min(end, _ms(now) + 1)
        if conn.execute("select 1 from entries where visit_time_ms >= ? and visit_time_ms < ? limit 1",
                        (start, end)).fetchone() is None:
            return []
    where, args = [], []
    if intent.kind != "any" and not soft:
        where.append("kind = ?")
        args.append(intent.kind)
    if intent.time_range is not None and not soft:
        where.append("visit_time_ms >= ? and visit_time_ms < ?")
        args += [_ms(intent.time_range.start), _ms(intent.time_range.end)]
    if now is not None:  # entries after `now` do not exist yet for this question (replayed evals)
        where.append("visit_time_ms <= ?")
        args.append(_ms(now))
    sql = "select * from entries" + (" where " + " and ".join(where) if where else "")
    rows = conn.execute(sql, args).fetchall()
    if intent.site and not soft:  # exact: a site the history never visited means no match, not a guess elsewhere
        rows = [r for r in rows if site_matches(r["url"], intent.site)]
    if not rows and not soft and reranker is not None and question and (intent.time_range or intent.site or intent.kind != "any"):
        # the parser's exact filters matched nothing (a misread time or site): let the reranker weigh the whole
        # question instead, with the parse as soft hints, rather than answer from a filter that may be wrong
        return execute(conn, intent.model_copy(update={"topic": question, "order": "relevance"}), embedder, tz,
                       default_limit=default_limit, reranker=reranker, now=now, question=question, rerank_k=rerank_k,
                       rerank_recent=rerank_recent, rerank_cover_days=rerank_cover_days,
                       rerank_cover_per_day=rerank_cover_per_day, rerank_cover_far_days=rerank_cover_far_days,
                       rerank_cover_far_per_day=rerank_cover_far_per_day, rerank_host_top=rerank_host_top,
                       rerank_host_per=rerank_host_per)
    if not rows:
        return []

    scored: list[tuple[sqlite3.Row, float | None]]
    if intent.topic and reranker is not None:
        if now is None:
            raise ValueError("execute needs `now` when a reranker is set")
        # the first stage reads the whole question, as it was trained; the topic only says there is one
        scores = _topic_scores(conn, {entry_doc_id(r) for r in rows}, question or intent.topic, embedder)
        scored = _rerank(conn, rows, scores, question or intent.topic, reranker, now, tz, rerank_k, rerank_recent,
                         rerank_cover_days, rerank_cover_per_day, rerank_cover_far_days, rerank_cover_far_per_day,
                         rerank_host_top, rerank_host_per, intent=intent)
        scored = [(r, s) for r, s in scored if s is not None]  # None: the reranker judged it unrelated
    elif intent.topic:
        scores = _topic_scores(conn, {entry_doc_id(r) for r in rows}, intent.topic, embedder)
        scored = [(r, scores.get(entry_doc_id(r))) for r in rows]
        scored = [(r, s) for r, s in scored if s is not None and s >= MIN_TOPIC_SCORE]
    else:
        scored = [(r, None) for r in rows]

    if intent.order == "relevance":
        scored.sort(key=lambda rs: (rs[1] or 0.0, rs[0]["visit_time_ms"]), reverse=True)
    elif intent.order == "oldest":
        scored.sort(key=lambda rs: rs[0]["visit_time_ms"])
    elif intent.order == "frequent":  # most runs of the same page or query in the filtered rows; one row each
        runs = _run_ids(rows)
        n_runs: dict = {}
        for key, run in set(runs.values()):
            n_runs[key] = n_runs.get(key, 0) + 1
        scored.sort(key=lambda rs: (n_runs[_run_key(rs[0])], rs[0]["visit_time_ms"]), reverse=True)
        seen: set = set()
        scored = [rs for rs in scored if not (_run_key(rs[0]) in seen or seen.add(_run_key(rs[0])))]
    else:
        scored.sort(key=lambda rs: rs[0]["visit_time_ms"], reverse=True)

    scored = _collapse_runs(scored, rows)
    zone = ZoneInfo(tz)
    return [
        Result(
            id=r["id"],
            kind=r["kind"],
            title=r["title"] or "",
            url=r["url"],
            query=r["query"],
            visit_time=datetime.fromtimestamp(r["visit_time_ms"] / 1000, zone),
            score=s,
        )
        for r, s in scored[: intent.limit or default_limit]
    ]
