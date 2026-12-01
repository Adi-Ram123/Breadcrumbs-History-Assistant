"""Decision 2 figure: time until ranked rows, two stages vs one stage, from bench_stages.py output.

usage: uv run --no-project --with matplotlib python ml/scripts/latency/plot_latency.py \\
           ml/research/results/latency/synth50k.jsonl ml/research/results/latency/decision2_latency.png
"""

import argparse
import json
import statistics

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FixedLocator, NullLocator  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("results")
ap.add_argument("out")
a = ap.parse_args()
rows = [json.loads(x) for x in open(a.results)]
n_entries = rows[0]["one-stage"]["n_candidates"]
sec = {c: statistics.median(r[c]["parse_ms"] + r[c]["execute_ms"] for r in rows) / 1000 for c in ("two-stage", "one-stage")}

INK, INK2, GRID = "#202124", "#5f6368", "#e8eaed"
plt.rcParams.update({"font.family": "Helvetica Neue", "font.size": 13})
fig, ax = plt.subplots(figsize=(10, 4.4), facecolor="white")
bars = [("Two stages\n(retriever, then reranker)", sec["two-stage"], "#7769a3"),
        ("One stage\n(reranker scores every entry)", sec["one-stage"], "#d2a47a")]
for y, (label, s, color) in zip([1, 0], bars):
    ax.barh(y, s - 1, left=1, height=0.35, color=color)  # bars span 1 s (the log axis edge) to s
    ax.text(s * 1.08, y, f"{s:.1f} s" if s < 10 else f"{s:.0f} s", va="center", fontsize=14, color=INK)
ax.set_yticks([1, 0], [b[0] for b in bars], fontsize=13, color=INK2)
ax.set_xscale("log")
ax.set_xlim(1, 1000)
ax.set_ylim(-0.6, 1.6)
ticks = [1, 3, 10, 30, 100, 300, 1000]
ax.xaxis.set_major_locator(FixedLocator(ticks))
ax.xaxis.set_minor_locator(NullLocator())
ax.set_xticklabels([str(t) for t in ticks], color=INK2)
ax.set_xlabel(f"Seconds until ranked rows appear ({n_entries:,}-entry history, log scale)", color=INK2, labelpad=8)
ax.grid(axis="x", color=GRID, linewidth=1)
ax.set_axisbelow(True)
for s in ("top", "right"):
    ax.spines[s].set_visible(False)
for s in ("left", "bottom"):
    ax.spines[s].set_color("#bdc1c6")
ax.tick_params(axis="y", length=0)
ax.tick_params(axis="x", length=5, color="#bdc1c6")
fig.tight_layout()
fig.savefig(a.out, dpi=200, facecolor="white")
print(a.out, {k: round(v, 1) for k, v in sec.items()})
