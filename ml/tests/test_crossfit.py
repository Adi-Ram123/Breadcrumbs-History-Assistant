from datetime import datetime
from zoneinfo import ZoneInfo

from breadcrumbs_ml.ltr.page_month_folds import assign

TZ = "America/Chicago"


def ms(month: int, day: int = 15) -> int:
    return int(datetime(2026, month, day, 12, tzinfo=ZoneInfo(TZ)).timestamp() * 1000)


def q(qid, ids, now="2026-10-01T00:00:00-05:00"):
    return {"id": qid, "expected_ids": ids, "now": now, "tz": TZ}


def test_folds_by_month_and_purge_shared_pages():
    entries = {"e1": ("p1", ms(6)), "e2": ("p2", ms(7)), "e3": ("p1", ms(7)), "e4": ("p3", ms(8)),
               "e5": ("p4", ms(6)), "e6": ("p4", ms(7)), "e7": ("p4", ms(9))}
    out = assign([q("q1", ["e1"]), q("q2", ["e2"]), q("q3", ["e3"]), q("q4", ["e4"]),
                  q("q5", ["e5", "e6", "e7"]), q("na", [], now="2026-07-10T00:00:00-05:00")], entries)
    assert (out["q1"]["fold"], out["q2"]["fold"], out["q4"]["fold"]) == ("a", "b", "a")
    assert out["q1"]["purged"] and out["q3"]["purged"]  # page p1 answers questions in both folds
    assert not out["q2"]["purged"] and not out["q4"]["purged"]
    assert out["q5"]["x"] and out["q5"]["purged"] and out["q5"]["fold"] == "b"  # 2 of 3 entries in fold b
    assert out["na"]["fold"] == "b" and out["na"]["purged"]
    train = {f: {p for r in out.values() if r["fold"] == f and not r["purged"] for p in r["pages"]} for f in "ab"}
    assert not train["a"] & train["b"]
