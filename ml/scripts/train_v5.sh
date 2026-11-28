#!/bin/bash
# Rebuild the final reranker (ltr-v5) from the synthetic history. Synthetic data only.
#   0. order questions: first / last of a time window and of a part of the day (build_varied, local Qwen)
#   1. pool every question through the app's own parser and executor (run-collapsed, order and parser facts)
#   2. cross-encoder training groups: 2 page-month folds + full (purged), with numeric hard negatives
#   3. cross-encoders (text v5) for each fold and the full set; serving settings fp16 / 128 tokens / batch 64
#   4. out-of-fold CE scores on the September varied fold (the LightGBM head's training and CV set)
#   5. LightGBM head: grouped CV against the previous head, export the better of two fixed configs
# Each stage is skipped when its output exists; logs go to data/runs/v5.log.
#
# usage: ml/scripts/train_v5.sh BASE_CE TRAIN_POOLS VARIED_POOLS SEPT_POOLS RESEARCH_DIR
#   BASE_CE       the research fine-tuned gte-reranker-modernbert-base checkpoint
#   TRAIN_POOLS   pools.jsonl of the fixed-style train questions (questions are read from it)
#   VARIED_POOLS  pools.jsonl of the varied-wording train questions
#   SEPT_POOLS    pools.jsonl of the September varied fold (head CV set)
#   RESEARCH_DIR  the research folder, ml/research (ORCAS pages for build_varied specs)
set -u
cd "$(dirname "$0")/../.."
BASE=$1; TRAIN=$2; VARIED=$3; SEPT=$4; RESEARCH=$5
export HF_HUB_OFFLINE=1 PYTORCH_ENABLE_MPS_FALLBACK=1
mkdir -p data/runs; L=data/runs/v5.log
log() { echo "$(date '+%H:%M') $*" | tee -a $L; }
die() { log "FAILED: $*"; exit 1; }
POOLF="--k 100 --cover-days 8 --cover-per-day 30 --cover-far-days 60 --cover-far-per-day 2 --host-top 10 --host-per 3"
V=data/ltr/v5; O=data/varied_order

# 0. first / last order questions (whole windows and parts of the day), written by the local Qwen
if [ ! -f $O/order.jsonl ]; then
  mkdir -p $O/all $O/narrow
  uv run python -m breadcrumbs_ml.training.build_varied specs --research $RESEARCH --out $O/all --per-type 380 --seed 11 >> $L 2>&1 || die specs
  uv run python -m breadcrumbs_ml.training.build_varied specs --research $RESEARCH --out $O/narrow --narrow --n-narrow 900 --seed 11 >> $L 2>&1 || die narrow
  uv run python - <<'PY' || die "order specs"
import json
O = "data/varied_order"
a = [json.loads(x) for x in open(f"{O}/all/train.specs.jsonl")]
n = [json.loads(x) for x in open(f"{O}/narrow/train.narrow.specs.jsonl")]
o = [s for s in a if s["type"] == "order"]
on = [s for s in n if s["type"] == "order"]
for i, s in enumerate(o):
    s["id"] = f"varied-o4-{i:04d}"
for i, s in enumerate(on):
    s["id"] = f"narrow-o4-{i:04d}"
open(f"{O}/order.specs.jsonl", "w").write("".join(json.dumps(s) + "\n" for s in o + on))
PY
  uv run python -m breadcrumbs_ml.training.build_varied write --dir $O --name order >> $L 2>&1 || die "order write"
fi
log "stage 0 done: $(wc -l < $O/order.jsonl) order questions"

# 1. pools through the app's parser and executor
mkdir -p $V
pool() {  # name questions-file
  [ -s $V/$1/pools.jsonl ] && return 0
  BREADCRUMBS_DEVICE=cpu uv run python -W ignore -m breadcrumbs_ml.ltr.data pools --parser rules --questions $2 $POOLF --out $V/$1 > data/runs/v5_pool_$1.log 2>&1
}
pool train $TRAIN & a=$!
pool varied $VARIED & b=$!
( pool sept $SEPT && pool order $O/order.jsonl ) & c=$!
wait $a || die "pool train"; wait $b || die "pool varied"; wait $c || die "pool sept/order"
log "stage 1 done"

# 2. CE training groups
P="$V/train $V/varied $V/order"
for F in 0 1; do
  [ -f data/train/v5-f$F/train.parquet ] || uv run python -W ignore -m breadcrumbs_ml.ltr.ce_groups --pools $P --fold $F --k 2 --out data/train/v5-f$F >> $L 2>&1 || die "groups f$F"
done
[ -f data/train/v5-full/train.parquet ] || uv run python -W ignore -m breadcrumbs_ml.ltr.ce_groups --pools $P --out data/train/v5-full >> $L 2>&1 || die "groups full"
log "stage 2 done"

# 3. cross-encoders: f0 and f1 in parallel, then full
TR="uv run python -m breadcrumbs_ml.training.train_reranker --base $BASE --features text --text-format v5 --max-cands 9 --max-length 160 --groups-per-batch 8 --micro-groups 4 --lr 2e-5"
train() { [ -f ml/models/reranker/ltrv5-ce-$1/reranker.json ] && return 0
  $TR --data data/train/v5-$1 --data data/train/synthetic:3000 --version ltrv5-ce-$1 > data/runs/v5_ce_$1.log 2>&1; }
train f0 & p0=$!; sleep 120; train f1 & p1=$!
wait $p0 || die "CE f0"; wait $p1 || die "CE f1"
train full || die "CE full"
for m in f0 f1 full; do
  uv run python -c "import json; p='ml/models/reranker/ltrv5-ce-$m/reranker.json'; c=json.load(open(p)); c.update(dtype='float16', infer_max_length=128, batch_size=64); json.dump(c, open(p,'w'), indent=1)"
done
log "stage 3 done"

# 4. head set: the September fold plus the new September order questions; out-of-fold CE scores
if [ ! -f $V/vsep/pools.jsonl ]; then
  mkdir -p $V/vsep
  uv run python - <<'PY' || die "vsep"
import json
V = "data/ltr/v5"
old = [x for x in open(f"{V}/sept/pools.jsonl").read().splitlines() if json.loads(x)["type"] != "no_answer"]
new = [x for x in open(f"{V}/order/pools.jsonl").read().splitlines() if json.loads(x)["now"][:7] == "2026-09"]
open(f"{V}/vsep/pools.jsonl", "w").write("".join(x + "\n" for x in old + new))
PY
fi
for F in 0 1; do
  d=$V/cf/f$F/vsep
  [ -f $d/pools.jsonl ] || uv run python -m breadcrumbs_ml.ltr.crossfit split --pools $V/vsep --fold-dir data/train/v5-f$F --out $V/cf/f$F >> $L 2>&1
  [ -f $d/scores/ltrv5-ce-f$F.npy ] || uv run python -m breadcrumbs_ml.ltr.data score --pools $d --model ml/models/reranker/ltrv5-ce-f$F > data/runs/v5_score_f$F.log 2>&1 || die "score f$F"
done
mkdir -p $V/vsep/scores
[ -f $V/vsep/scores/v5-cf.npy ] || uv run python -m breadcrumbs_ml.ltr.crossfit merge --pools $V/vsep --name v5-cf \
  --parts $V/cf/f0/vsep:ltrv5-ce-f0 $V/cf/f1/vsep:ltrv5-ce-f1 >> $L 2>&1 || die merge
log "stage 4 done"

# 5. LightGBM head (grouped CV, export)
uv run --group train python ml/scripts/train_head.py --pools $V/vsep --ce v5-cf --tag v5 \
  --export ml/models/reranker/ltr-v5 --serve-ce ml/models/reranker/ltrv5-ce-full --out data/results/head_cv_v5.json >> $L 2>&1 || die head
log "ALL STAGES DONE"
