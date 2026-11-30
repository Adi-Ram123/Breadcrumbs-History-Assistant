"""Evaluation harness: label stage (parser -> Intent), fetch stage (Intent -> IDs), end to end, and answers.

Usage:
  uv run python eval/run.py [--set dev|heldback] [--replay] [--json out.json]

Builds the app from backend/.env and the environment (PARSER, EMBEDDER, RERANKER, LLM_MODE), loads
fixtures/seed_history.json into a fresh database at DB_PATH (default data/eval.db), runs the question set,
and compares the scores with eval/pass_bars.toml. --replay answers from recorded LLM responses
(eval/llm_replay.jsonl), so a graded run needs no model weights for the answer step.
Exit code: 0 when every measured bar passes, 1 when one fails, 2 when the set has no questions.
"""

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "eval"))
QUESTIONS = REPO_ROOT / "fixtures" / "questions"
SEED = REPO_ROOT / "fixtures" / "seed_history.json"
REPLAY = REPO_ROOT / "eval" / "llm_replay.jsonl"


def load_questions(set_name: str) -> list[dict]:
    questions = []
    for path in sorted((QUESTIONS / set_name).glob("*.jsonl")):
        questions += [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return questions


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", choices=["dev", "heldback"], default="dev")
    ap.add_argument("--replay", action="store_true", help="use recorded LLM responses (graded runs)")
    ap.add_argument("--record", action="store_true", help="run the local LLM and save its responses for --replay")
    ap.add_argument("--json", type=Path, help="also write the full report here")
    args = ap.parse_args()

    questions = load_questions(args.set)
    if not questions:
        print(f"0 questions in fixtures/questions/{args.set}: write them by hand first (see fixtures/README.md)")
        return 2

    os.environ.setdefault("DB_PATH", str(REPO_ROOT / "data" / "eval.db"))
    if args.replay or args.record:
        os.environ["LLM_MODE"] = "replay" if args.replay else "record"
        os.environ.setdefault("BREADCRUMBS_LLM_REPLAY", str(REPLAY))
    from app.config import Settings
    from harness import check_bars, run_eval

    settings = Settings()
    report = run_eval(questions, json.loads(SEED.read_text()), settings)
    bars = tomllib.loads((REPO_ROOT / "eval" / "pass_bars.toml").read_text())
    failed = check_bars(report, bars)

    print(f"{report['n']} questions in {args.set} | parser={settings.parser} embedder={settings.embedder} "
          f"reranker={settings.reranker} llm={settings.llm_mode}")
    for section in ("label", "fetch", "end_to_end", "answer"):
        for name, value in report[section].items():
            bar = bars.get(section, {}).get(name)
            mark = "" if bar is None else ("  FAIL" if any(f.startswith(f"{section}.{name} ") for f in failed) else "  ok")
            print(f"  {section}.{name:<26} {value:>6.3g}" + ("" if bar is None else f"  (bar {bar:g}){mark}"))
    for m in report["misses"]:
        print(f"  miss {m['id']}: {m['question']!r} -> {m['intent']} returned {m['returned'][:5]} expected {m['expected_ids']}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=2, default=str))
    print("PASS" if not failed else "FAIL: " + "; ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
