"""
Local text embeddings — the vector layer behind AI Memory / semantic search.

Why local, not an API
----------------------
This project has no embeddings API configured today — Anthropic doesn't
offer one, and adding OpenAI's just for embeddings would mean a second
provider, a second API key, and a second point of failure for what is
fundamentally a nice-to-have (semantic recall over past ideas/titles/
hooks/scripts), not core generation. `torch` is already a required
dependency (openai-whisper, see requirements.txt), so sentence-transformers'
small MiniLM model adds no new heavyweight dependency stack — just a
~80MB one-time model download, then fully offline and free to run.

db.py stores embeddings as raw float32 bytes (stdlib `array`, no numpy
dependency at that layer) precisely so this module — and its heavier
torch/sentence-transformers import chain — stays optional and isolated:
nothing else in the pipeline breaks if this module or its dependency isn't
installed.
"""
from __future__ import annotations

import logging
import threading
from array import array

import numpy as np

logger = logging.getLogger(__name__)

MODEL_NAME = "all-MiniLM-L6-v2"
EMBEDDING_DIM = 384

_model = None
_lock = threading.Lock()


def _get_model():
    global _model
    if _model is None:
        with _lock:
            if _model is None:   # re-check inside the lock
                logger.info(f"Loading embedding model '{MODEL_NAME}' (first call only)…")
                from sentence_transformers import SentenceTransformer
                _model = SentenceTransformer(MODEL_NAME)
    return _model


_unavailable: str | None = None   # set once the model can't be loaded at all


def _note_failure(exc: Exception, what: str) -> None:
    """Log a missing model / package ONCE per process (it used to warn on every call)."""
    global _unavailable
    if isinstance(exc, ImportError):
        if _unavailable is None:
            _unavailable = str(exc)
            logger.warning(f"Semantic memory disabled — embedding model unavailable ({exc}). "
                           f"Install sentence-transformers to enable it.")
        return
    logger.warning(f"{what} failed, returning zero vector(s): {exc}")


def embed(text: str) -> np.ndarray:
    """
    Return a 384-dim float32 embedding for *text*. Never raises — returns a
    zero vector on failure (model unavailable, empty text) so callers can
    treat it as "no match" rather than crash the calling pipeline stage.
    """
    if not text or not text.strip() or _unavailable:
        return np.zeros(EMBEDDING_DIM, dtype=np.float32)
    try:
        model = _get_model()
        vec = model.encode(text, convert_to_numpy=True, show_progress_bar=False)
        return vec.astype(np.float32)
    except Exception as exc:
        _note_failure(exc, "Embedding")
        return np.zeros(EMBEDDING_DIM, dtype=np.float32)


def embed_batch(texts: list[str]) -> np.ndarray:
    """Batch version — much faster than calling embed() per item in a loop."""
    if not texts or _unavailable:
        return np.zeros((len(texts or []), EMBEDDING_DIM), dtype=np.float32)
    try:
        model = _get_model()
        vecs = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
        return vecs.astype(np.float32)
    except Exception as exc:
        _note_failure(exc, "Batch embedding")
        return np.zeros((len(texts), EMBEDDING_DIM), dtype=np.float32)


def to_blob(vector: np.ndarray) -> bytes:
    """Pack a float32 vector into raw bytes for db.py's BLOB column (no numpy at that layer)."""
    return array("f", vector.astype(np.float32).tolist()).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    """Unpack db.py's raw float32 bytes back into a numpy vector."""
    a = array("f")
    a.frombytes(blob)
    return np.array(a, dtype=np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0:
        return 0.0
    return float(np.dot(a, b) / denom)


def cosine_similarity_batch(query: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """query: shape (D,); matrix: shape (N, D) -> similarities: shape (N,)."""
    if matrix.shape[0] == 0:
        return np.zeros(0, dtype=np.float32)
    query_norm = float(np.linalg.norm(query))
    matrix_norms = np.linalg.norm(matrix, axis=1)
    denom = query_norm * matrix_norms
    denom[denom == 0] = 1e-9
    return (matrix @ query) / denom
