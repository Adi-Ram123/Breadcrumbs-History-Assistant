"""Local LLM client: Qwen3-4B-Instruct (4-bit) through MLX-LM, in-process. Implements app.ports.LLMClient.

Modes: live (call the local model), record (call and save the response keyed by
request hash), replay (return the saved response; graded runs use this).

The model path comes from BREADCRUMBS_LLM (default ml/models/llm/qwen3-4b-instruct-2507-4bit).
Recorded responses go to BREADCRUMBS_LLM_REPLAY (default data/llm_replay.jsonl). They can
quote the user's history, so they live under the gitignored data/ folder.
Decoding is greedy (temperature 0). MLX-LM has no grammar-constrained decoding, so the
schema is given in the prompt and callers validate the JSON they get back.
"""

import hashlib
import json
import os
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MODEL = REPO_ROOT / "ml" / "models" / "llm" / "qwen3-4b-instruct-2507-4bit"
DEFAULT_REPLAY = REPO_ROOT / "data" / "llm_replay.jsonl"


def request_key(model: str, messages: list[dict[str, str]], json_schema: dict) -> str:
    blob = json.dumps({"model": model, "messages": messages, "schema": json_schema}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


class LocalLLMClient:
    def __init__(
        self,
        mode: str,
        model_path: str | Path | None = None,
        replay_path: str | Path | None = None,
        max_tokens: int = 512,  # 256 cut replies off mid-citation list (about 10 tokens per id)
    ) -> None:
        if mode not in ("live", "record", "replay"):
            raise ValueError(f"unknown LLM mode {mode!r}")
        self.mode = mode
        self.model_path = str(model_path or os.environ.get("BREADCRUMBS_LLM") or DEFAULT_MODEL)
        self.model_name = Path(self.model_path).name
        self.replay_path = Path(replay_path or os.environ.get("BREADCRUMBS_LLM_REPLAY") or DEFAULT_REPLAY)
        self.max_tokens = max_tokens
        self._model = None
        self._tokenizer = None
        self._lock = threading.Lock()
        self._replay: dict[str, str] | None = None

    def _load_replay(self) -> dict[str, str]:
        if self._replay is None:
            self._replay = {}
            if self.replay_path.exists():
                for line in self.replay_path.read_text().splitlines():
                    if line.strip():
                        row = json.loads(line)
                        self._replay[row["key"]] = row["response"]
        return self._replay

    def _generate(self, messages: list[dict[str, str]]) -> str:
        with self._lock:  # MLX is not safe to call from several threads at once
            if self._model is None:
                if os.environ.get("BREADCRUMBS_LLM_DEVICE") == "cpu":
                    import mlx.core as mx

                    mx.set_default_device(mx.cpu)
                from mlx_lm import load

                self._model, self._tokenizer = load(self.model_path)
            from mlx_lm import generate

            prompt = self._tokenizer.apply_chat_template(messages, add_generation_prompt=True, tokenize=False)
            return generate(self._model, self._tokenizer, prompt=prompt, max_tokens=self.max_tokens, verbose=False)

    def complete(self, messages: list[dict[str, str]], json_schema: dict) -> str:
        key = request_key(self.model_name, messages, json_schema)
        if self.mode == "replay":
            replay = self._load_replay()
            if key not in replay:
                raise KeyError(f"no recorded response for request {key[:12]}")
            return replay[key]
        out = self._generate(messages)
        if self.mode == "record":
            self.replay_path.parent.mkdir(parents=True, exist_ok=True)
            with self.replay_path.open("a") as f:
                f.write(json.dumps({"key": key, "response": out}) + "\n")
            self._load_replay()[key] = out
        return out
