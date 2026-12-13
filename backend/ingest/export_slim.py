"""Build the slim deployment assets (ONNX encoder + precomputed vectors).

The reference build embeds chunks with torch and stores them in Chroma. The
slim profile used by 512 MB hosts swaps those for:

* ``data/models/minilm-onnx/{model.onnx,tokenizer.json}`` - the same pinned
  MiniLM weights, exported to ONNX by the model authors.
* ``data/slim/embeddings.npy`` - one L2-normalised row per chunk, produced by
  that ONNX encoder so query vectors and chunk vectors share one vector space.

Usage (from ``backend/``):

    python -m ingest.export_slim               # download model if needed
    python -m ingest.export_slim --offline     # require an existing model copy
    python -m ingest.export_slim --check-torch # compare against torch vectors
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

import numpy as np

from config import (
    CHUNKS_DIR,
    EMBED_DIM,
    ONNX_MODEL_DIR,
    SETTINGS,
    SLIM_DIR,
    SLIM_EMBEDDINGS,
)

ONNX_FILE = "onnx/model.onnx"
TOKENIZER_FILE = "tokenizer.json"


class ExportError(RuntimeError):
    """Raised when slim assets cannot be produced."""


def _read_chunks(path: Path):
    from ingest.schema import Chunk

    chunks = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                chunks.append(Chunk(**json.loads(line)))
    if not chunks:
        raise ExportError(f"No chunks found in {path}")
    return chunks


def ensure_model(offline: bool = False) -> tuple[Path, Path]:
    """Place ``model.onnx`` and ``tokenizer.json`` under ``data/models``."""
    model_path = ONNX_MODEL_DIR / "model.onnx"
    tokenizer_path = ONNX_MODEL_DIR / "tokenizer.json"
    ONNX_MODEL_DIR.mkdir(parents=True, exist_ok=True)

    if model_path.exists() and tokenizer_path.exists():
        print(f"[ok] model present: {model_path}")
        return model_path, tokenizer_path

    if offline:
        raise ExportError(
            f"Offline mode but {model_path} or {tokenizer_path} is missing"
        )

    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:  # pragma: no cover
        raise ExportError("huggingface_hub is required to download the model") from exc

    for filename, target in (
        (ONNX_FILE, model_path),
        (TOKENIZER_FILE, tokenizer_path),
    ):
        if target.exists():
            continue
        print(f"[..] downloading {SETTINGS.embed_model}/{filename}")
        cached = hf_hub_download(
            repo_id=SETTINGS.embed_model,
            filename=filename,
            revision=SETTINGS.embed_revision,
        )
        shutil.copyfile(cached, target)
    return model_path, tokenizer_path


def build(offline: bool = False, check_torch: bool = False) -> dict:
    chunks_path = CHUNKS_DIR / "chunks.jsonl"
    if not chunks_path.exists():
        raise ExportError(
            f"{chunks_path} missing; run `python -m ingest.refresh` first"
        )

    model_path, tokenizer_path = ensure_model(offline=offline)
    chunks = _read_chunks(chunks_path)

    from rag.onnx_encoder import OnnxEncoder

    started = time.perf_counter()
    encoder = OnnxEncoder(model_path, tokenizer_path)
    matrix = encoder.encode(
        [chunk.text for chunk in chunks],
        batch_size=32,
        normalize_embeddings=True,
        convert_to_numpy=True,
    )
    elapsed = time.perf_counter() - started

    if matrix.shape != (len(chunks), EMBED_DIM):
        raise ExportError(f"Unexpected matrix shape {matrix.shape}")

    SLIM_DIR.mkdir(parents=True, exist_ok=True)
    np.save(SLIM_EMBEDDINGS, matrix.astype(np.float32))
    print(f"[ok] chunks={len(chunks)} dim={matrix.shape[1]} in {elapsed:.2f}s")
    print(f"[ok] wrote {SLIM_EMBEDDINGS}")

    summary = {
        "chunks": len(chunks),
        "dim": int(matrix.shape[1]),
        "seconds": round(elapsed, 3),
        "embeddings": str(SLIM_EMBEDDINGS),
        "model": str(model_path),
    }

    if check_torch:
        summary["torch_parity"] = _torch_parity(matrix, chunks)
    return summary


def _torch_parity(matrix: np.ndarray, chunks) -> dict:
    """Compare the ONNX vectors with the reference torch encoder."""
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        print("[skip] torch not installed; parity check needs requirements.txt")
        return {"available": False}

    torch_model = SentenceTransformer(
        SETTINGS.embed_model, revision=SETTINGS.embed_revision
    )
    reference = torch_model.encode(
        [chunk.text for chunk in chunks],
        batch_size=32,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
    )
    cosine = np.sum(matrix * reference, axis=1)
    worst = float(cosine.min())
    print(f"[ok] min cosine vs torch: {worst:.6f}")
    return {"available": True, "min_cosine": round(worst, 6)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build slim retrieval assets.")
    parser.add_argument(
        "--offline", action="store_true", help="Fail instead of downloading"
    )
    parser.add_argument(
        "--check-torch",
        action="store_true",
        help="Compare ONNX vectors with the torch encoder",
    )
    args = parser.parse_args(argv)

    try:
        summary = build(offline=args.offline, check_torch=args.check_torch)
    except ExportError as exc:
        print(f"[fail] {exc}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
