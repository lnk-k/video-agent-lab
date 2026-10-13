"""Local, versioned BGE baseline; model download is an explicit CLI step."""
import argparse
import hashlib
import json
import re
from functools import lru_cache
from importlib.metadata import version
from threading import Lock
from uuid import uuid4

import numpy as np
from opencc import OpenCC

from .config import Settings
from .search import candidates

MODEL = "BAAI/bge-small-zh-v1.5"
REVISION = "7999e1d3359715c523056ef9478215996d62a620"
INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
_LOCK = Lock()
_NORMALIZE = OpenCC("t2s")


class SemanticUnavailable(RuntimeError):
    pass


def model_config():
    return {"model": MODEL, "revision": REVISION, "pooling": "cls", "normalize": True,
            "query_instruction": INSTRUCTION, "text_normalization": "opencc-t2s",
            "max_length": 512, "device": "cpu", "schema": 1,
            "libraries": {p: version(p) for p in (
                "sentence-transformers", "transformers", "torch", "opencc-python-reimplemented")}}


@lru_cache(maxsize=1)
def load_model(data_dir):
    try:
        from huggingface_hub import snapshot_download
        from sentence_transformers import SentenceTransformer
        import torch
        torch.set_num_threads(4)
        path = snapshot_download(MODEL, revision=REVISION, cache_dir=data_dir / "models",
                                 local_files_only=True,
                                 allow_patterns=["*.json", "*.txt", "*.safetensors"])
        model = SentenceTransformer(path, device="cpu", local_files_only=True,
                                    trust_remote_code=False)
        model.max_seq_length = 512
        return model
    except Exception as exc:
        raise SemanticUnavailable(
            "语义模型不可用；请先安装 .[semantic] 并运行 python -m video_agent.semantic --download"
        ) from exc


def cache_key(project_id, unit, rows, config):
    payload = {"project_id": project_id, "unit": unit, "rows": rows, "config": config}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def semantic_search(settings, project_id, query, limit, unit="segment"):
    rows = candidates(settings, project_id, unit)
    return semantic_search_rows(settings, project_id, rows, query, limit, unit)


def semantic_search_rows(settings, project_id, rows, query, limit, unit="segment"):
    """Same model, preprocessing, cache and ranking for an explicit candidate set."""
    if not rows or not re.search(r"\w", query):
        return {"results": [], "cache_hit": False, "model": MODEL, "revision": REVISION}
    # Serialize local inference and cache writes within the API process.
    with _LOCK:
        model = load_model(settings.data_dir)
        config = model_config()
        key = cache_key(project_id, unit, rows, config)
        directory = settings.data_dir / "embeddings"
        directory.mkdir(exist_ok=True, parents=True)
        path = directory / f"{key}.npz"
        hit = False
        if path.exists():
            try:
                with np.load(path, allow_pickle=False) as saved:
                    vectors, truncated = saved["vectors"], saved["truncated"]
                hit = (vectors.shape == (len(rows), model.get_sentence_embedding_dimension())
                       and truncated.shape == (len(rows),) and np.isfinite(vectors).all())
            except (ValueError, OSError, KeyError):
                hit = False
        if not hit:
            texts = [_NORMALIZE.convert(row["text"]) for row in rows]
            truncated = np.array([len(model.tokenizer.encode(t, truncation=False)) > 512 for t in texts])
            vectors = model.encode(texts, normalize_embeddings=True, batch_size=16,
                                   show_progress_bar=False, convert_to_numpy=True)
            temporary = directory / f"{key}.{uuid4().hex}.tmp"
            try:
                with temporary.open("wb") as out:
                    np.savez_compressed(out, vectors=vectors, truncated=truncated)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        query_text = INSTRUCTION + _NORMALIZE.convert(query)
        query_truncated = len(model.tokenizer.encode(query_text, truncation=False)) > 512
        query_vector = model.encode([query_text], normalize_embeddings=True,
                                    show_progress_bar=False, convert_to_numpy=True)[0]
        scores = vectors @ query_vector
    ranked = sorted(range(len(rows)), key=lambda i: (-float(scores[i]), rows[i]["video_id"], rows[i]["start_ms"]))[:limit]
    results = []
    for i in ranked:
        item = dict(rows[i], score=float(scores[i]), embedding_truncated=bool(truncated[i]))
        item["preview_url"] = f'/videos/{item["video_id"]}/source#t={item["start_ms"]/1000},{item["end_ms"]/1000}'
        results.append(item)
    return {"results": results, "cache_hit": bool(hit), "index_key": key,
            "embedding_config": config, "query_truncated": query_truncated}


def main():
    parser = argparse.ArgumentParser(description="预下载固定版本的中文语义检索模型")
    parser.add_argument("--download", action="store_true", required=True)
    parser.parse_args()
    from huggingface_hub import snapshot_download
    settings = Settings.from_env()
    path = snapshot_download(MODEL, revision=REVISION, cache_dir=settings.data_dir / "models",
                             allow_patterns=["*.json", "*.txt", "*.safetensors"])
    print(path)


if __name__ == "__main__":
    main()
