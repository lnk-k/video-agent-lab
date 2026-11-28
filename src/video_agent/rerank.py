"""Local, offline Cross-Encoder reranker; model download is an explicit CLI step."""
import argparse
import math
from functools import lru_cache
from importlib.metadata import version
from threading import Lock

from opencc import OpenCC

from .config import Settings

MODEL = "BAAI/bge-reranker-base"
REVISION = "2cfc18c9415c912f9d8155881c133215df768a70"
_LOCK = Lock()
_NORMALIZE = OpenCC("t2s")


class RerankUnavailable(RuntimeError):
    pass


def reranker_config():
    return {
        "model": MODEL,
        "revision": REVISION,
        "max_length": 512,
        "device": "cpu",
        "activation": "sigmoid",
        "text_normalization": "opencc-t2s",
        "schema": 1,
        "libraries": {
            p: version(p)
            for p in ("sentence-transformers", "transformers", "torch", "opencc-python-reimplemented")
        },
    }


@lru_cache(maxsize=1)
def load_reranker(data_dir):
    try:
        from huggingface_hub import snapshot_download
        from sentence_transformers import CrossEncoder
        import torch

        torch.set_num_threads(4)
        path = snapshot_download(
            MODEL,
            revision=REVISION,
            cache_dir=data_dir / "models",
            local_files_only=True,
            allow_patterns=["*.json", "*.txt", "*.model", "*.safetensors"],
        )
        return CrossEncoder(
            path,
            device="cpu",
            max_length=512,
            local_files_only=True,
            trust_remote_code=False,
        )
    except Exception as exc:
        raise RerankUnavailable(
            "重排模型不可用；请先运行 python -m video_agent.rerank --download 预下载本地模型"
        ) from exc


def _sigmoid(value):
    x = float(value)
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def rerank_rows(settings, query, rows, limit):
    """Score candidate rows with local Cross-Encoder and return top-limit sorted rows."""
    if not rows:
        return []
    query_norm = _NORMALIZE.convert(query)
    pairs = [(query_norm, _NORMALIZE.convert(row["text"])) for row in rows]
    with _LOCK:
        model = load_reranker(settings.data_dir)
        raw_scores = model.predict(pairs, batch_size=16, show_progress_bar=False)
    scored = []
    for row, raw in zip(rows, raw_scores):
        item = dict(row)
        item["rerank_logit"] = float(raw)
        item["rerank_score"] = _sigmoid(raw)
        item["score"] = item["rerank_score"]
        scored.append(item)
    scored.sort(key=lambda x: (-x["rerank_score"], x["video_id"], x["start_ms"]))
    return scored[:limit]


def main():
    parser = argparse.ArgumentParser(description="预下载本地中文 Cross-Encoder 重排模型")
    parser.add_argument("--download", action="store_true", required=True)
    parser.parse_args()
    from huggingface_hub import snapshot_download

    settings = Settings.from_env()
    path = snapshot_download(
        MODEL,
        revision=REVISION,
        cache_dir=settings.data_dir / "models",
        allow_patterns=["*.json", "*.txt", "*.model", "*.safetensors", "pytorch_model.bin"],
    )
    print(path)


if __name__ == "__main__":
    main()
