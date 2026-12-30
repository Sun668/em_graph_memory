"""Memory embedding index: OpenAI-compatible API or local DRAGON dual-encoder."""

from __future__ import annotations

import os
import platform
import time
from importlib import metadata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from common.llm import record_model_usage, set_api_key_from_env
from em_graph.build.models import EMGraph
from em_graph.cache.text_embeddings import TextEmbeddingCache, text_digest
from em_graph.recall.tokenize import memory_search_text

DEFAULT_MODEL = "doubao-embedding-vision"
_API_BATCH_SIZE = 10  # Volcengine Ark embeddings API max input batch size
_LOCAL_BATCH_SIZE = 16
_MAX_RETRIES = 10
_INDEX_FORMAT_VERSION = "v3"
_LEGACY_INDEX_FORMAT_VERSION = "v2"
L2_NORMALIZATION = "l2_float32_v1"
NO_NORMALIZATION = "none_float32_v1"
SUPPORTED_NORMALIZATIONS = {L2_NORMALIZATION, NO_NORMALIZATION}


def _api_batch_size(model_name: str) -> int:
    if model_name not in {"text-embedding-3-small", "text-embedding-3-large"}:
        return _API_BATCH_SIZE
    size = int(os.environ.get("EM_GRAPH_OPENAI_EMBED_BATCH_SIZE", str(_API_BATCH_SIZE)))
    if not 1 <= size <= 2048:
        raise ValueError("OpenAI embedding batch size must be between 1 and 2048")
    return size

# Short aliases → (query_encoder_id, context_encoder_id)
_DRAGON_MODELS = {
    "dragon": (
        "facebook/dragon-plus-query-encoder",
        "facebook/dragon-plus-context-encoder",
    ),
    "dragon+": (
        "facebook/dragon-plus-query-encoder",
        "facebook/dragon-plus-context-encoder",
    ),
    "dragon-plus": (
        "facebook/dragon-plus-query-encoder",
        "facebook/dragon-plus-context-encoder",
    ),
    "dragon-roberta": (
        "facebook/dragon-roberta-query-encoder",
        "facebook/dragon-roberta-context-encoder",
    ),
}
_DRAGON_REVISIONS = {
    "dragon-plus": (
        "2d3808c087119b953f8494b7638c216c71712cee",
        "68074e7406bb0061b0d049b58592acafae00e9d4",
    ),
}


def _l2_normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return (vectors / norms).astype(np.float32)


def _batch_wait() -> float:
    return float(os.environ.get("EM_GRAPH_EMBED_WAIT", "1.0"))


def _resolve_dragon(model_name: str) -> Optional[Tuple[str, str]]:
    key = str(model_name or "").strip()
    if key in _DRAGON_MODELS:
        return _DRAGON_MODELS[key]
    if key.startswith("facebook/dragon-plus"):
        return _DRAGON_MODELS["dragon-plus"]
    if key.startswith("facebook/dragon-roberta"):
        return _DRAGON_MODELS["dragon-roberta"]
    return None


def dragon_encoder_ids(model_name: str) -> Optional[Tuple[str, str]]:
    """Return the exact query/context encoder ids for a DRAGON alias."""
    return _resolve_dragon(model_name)


def dragon_encoder_revisions(
    model_name: str,
) -> Optional[Tuple[str, str]]:
    resolved = _resolve_dragon(model_name)
    if resolved == _DRAGON_MODELS["dragon-plus"]:
        return _DRAGON_REVISIONS["dragon-plus"]
    return None


def embedding_query_role(model_name: str) -> str:
    """Return the cache role used to encode queries for this model."""
    return "query" if _resolve_dragon(model_name) is not None else "context"


def embedding_protocol_identity(
    model_name: str,
    normalization: str,
    *,
    runtime_identity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve the vector protocol fields that must travel with artifacts."""
    encoders = dragon_encoder_ids(model_name)
    revisions = dragon_encoder_revisions(model_name)
    if encoders is None:
        identity = {
            "model": str(model_name),
            "normalization": str(normalization),
            "query_role": "context",
        }
        if runtime_identity is not None:
            identity["runtime"] = dict(runtime_identity)
        return identity
    identity = {
        "model": str(model_name),
        "normalization": str(normalization),
        "query_role": "query",
        "query_encoder": encoders[0],
        "context_encoder": encoders[1],
        "query_encoder_revision": revisions[0] if revisions else None,
        "context_encoder_revision": revisions[1] if revisions else None,
        "pooling": "last_hidden_state_cls",
        "tokenizer": encoders[0],
        "tokenizer_revision": revisions[0] if revisions else None,
        "max_length": 512,
        "similarity": "raw_dot_product",
    }
    if runtime_identity is not None:
        identity["runtime"] = dict(runtime_identity)
    return identity


def embedding_runtime_identity(model_name: str) -> Dict[str, Any]:
    """Resolve local-library/device identity for a pinned local encoder."""
    if _resolve_dragon(model_name) is None:
        return {}
    import torch

    packages = {}
    for name in ("torch", "transformers", "tokenizers", "numpy"):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError as exc:
            raise RuntimeError(
                f"required local embedding dependency is missing: {name}"
            ) from exc
    return {
        "python": platform.python_version(),
        "packages": packages,
        "device": "cuda" if torch.cuda.is_available() else "cpu",
        "cuda_runtime": str(torch.version.cuda or "none"),
    }


@dataclass
class MemoryEmbeddingIndex:
    memory_ids: List[str]
    vectors: np.ndarray  # (n, d), normalization bound by ``normalization``
    model_name: str
    text_digests: List[str] = field(default_factory=list)
    normalization: str = L2_NORMALIZATION
    use_text_cache: bool = True
    _client: Any = field(default=None, repr=False, compare=False)
    _dragon: Any = field(default=None, repr=False, compare=False)
    _text_cache: Any = field(default=None, repr=False, compare=False)
    _query_cache: Any = field(default=None, repr=False, compare=False)
    strict_query_cache: bool = field(default=False, repr=False, compare=False)
    _embedding_request_count: int = field(
        default=0, repr=False, compare=False
    )
    _embedding_input_tokens: int = field(
        default=0, repr=False, compare=False
    )

    def _is_dragon(self) -> bool:
        return _resolve_dragon(self.model_name) is not None

    def __post_init__(self) -> None:
        if self.normalization not in SUPPORTED_NORMALIZATIONS:
            raise ValueError(
                f"unsupported embedding normalization {self.normalization!r}"
            )

    def _get_client(self):
        if self._client is None:
            set_api_key_from_env()
            from openai import OpenAI

            self._client = OpenAI(
                api_key=os.environ.get("OPENAI_API_KEY"),
                base_url=os.environ.get("OPENAI_BASE_URL") or None,
                timeout=float(os.environ.get("EM_GRAPH_EMBED_TIMEOUT", "180")),
            )
        return self._client

    def _get_dragon(self):
        if self._dragon is not None:
            return self._dragon
        resolved = _resolve_dragon(self.model_name)
        if resolved is None:
            raise RuntimeError(f"Not a DRAGON model: {self.model_name}")
        q_id, c_id = resolved
        revisions = dragon_encoder_revisions(self.model_name)
        if revisions is None:
            raise RuntimeError(
                f"DRAGON revisions are not pinned for {self.model_name}"
            )
        q_revision, c_revision = revisions
        import torch
        from transformers import AutoModel, AutoTokenizer

        device = "cuda" if torch.cuda.is_available() else "cpu"
        print(f"Loading DRAGON on {device}: query={q_id}", flush=True)
        tokenizer = AutoTokenizer.from_pretrained(
            q_id,
            revision=q_revision,
        )
        query_encoder = AutoModel.from_pretrained(
            q_id,
            revision=q_revision,
        ).to(device).eval()
        context_encoder = AutoModel.from_pretrained(
            c_id,
            revision=c_revision,
        ).to(device).eval()
        self._dragon = {
            "tokenizer": tokenizer,
            "query": query_encoder,
            "context": context_encoder,
            "device": device,
            "torch": torch,
        }
        return self._dragon

    def _get_text_cache(self) -> TextEmbeddingCache:
        if self._text_cache is None:
            self._text_cache = TextEmbeddingCache()
        return self._text_cache

    def _embed_batch_api(self, batch: Sequence[str]) -> np.ndarray:
        from openai import APIConnectionError, APITimeoutError, RateLimitError

        client = self._get_client()
        last_err: Optional[Exception] = None
        started = time.perf_counter()
        for attempt in range(_MAX_RETRIES):
            try:
                resp = client.embeddings.create(
                    model=self.model_name, input=list(batch)
                )
                record_model_usage(
                    operation="embedding",
                    requested_model=self.model_name,
                    response=resp,
                    wall_seconds=time.perf_counter() - started,
                )
                self._embedding_request_count += 1
                usage = getattr(resp, "usage", None)
                input_tokens = getattr(
                    usage,
                    "prompt_tokens",
                    getattr(usage, "total_tokens", 0),
                )
                self._embedding_input_tokens += int(input_tokens or 0)
                ordered = sorted(resp.data, key=lambda row: row.index)
                return np.asarray(
                    [row.embedding for row in ordered], dtype=np.float32
                )
            except (RateLimitError, APIConnectionError, APITimeoutError) as exc:
                last_err = exc
                sleep_s = min(45.0, (2**attempt) * 0.75)
                print(
                    f"  embed retry {attempt + 1}/{_MAX_RETRIES} "
                    f"({type(exc).__name__}); sleep {sleep_s:.1f}s",
                    flush=True,
                )
                time.sleep(sleep_s)
        raise RuntimeError(
            f"Embedding failed after {_MAX_RETRIES} retries"
        ) from last_err

    def _embed_batch_dragon(
        self, batch: Sequence[str], *, role: str
    ) -> np.ndarray:
        pack = self._get_dragon()
        torch = pack["torch"]
        encoder = pack["query"] if role == "query" else pack["context"]
        tokenizer = pack["tokenizer"]
        device = pack["device"]
        inputs = tokenizer(
            list(batch),
            padding=True,
            truncation=True,
            max_length=512,
            return_tensors="pt",
        )
        inputs = {k: v.to(device) for k, v in inputs.items()}
        with torch.no_grad():
            out = encoder(**inputs).last_hidden_state[:, 0, :]
        return out.detach().cpu().numpy().astype(np.float32)

    def _embed_texts(
        self,
        texts: Sequence[str],
        *,
        role: str = "context",
        show_progress: bool = False,
        text_cache: Optional[TextEmbeddingCache] = None,
    ) -> np.ndarray:
        """Embed texts; fill from ``text_cache`` when provided."""
        cleaned = [str(t or " ").strip() or " " for t in texts]
        if not cleaned:
            return np.zeros((0, 0), dtype=np.float32)

        out: List[Optional[np.ndarray]] = [None] * len(cleaned)
        missing_positions: Dict[str, List[int]] = {}
        for i, text in enumerate(cleaned):
            hit = (
                text_cache.get(text, self.model_name, role)
                if text_cache is not None
                else None
            )
            if hit is not None:
                out[i] = hit
            else:
                missing_positions.setdefault(text, []).append(i)

        # One full text/model/role key must have exactly one vector. Request
        # duplicate missing texts once, then restore their original positions.
        # This also prevents later batches from requesting a key just populated
        # by an earlier batch with a slightly different provider vector.
        miss_idx = [positions[0] for positions in missing_positions.values()]

        if show_progress:
            n_hit = len(cleaned) - sum(map(len, missing_positions.values()))
            print(
                f"  text-cache hits {n_hit}/{len(cleaned)}; "
                f"embedding {len(miss_idx)} misses",
                flush=True,
            )

        if miss_idx:
            local = self._is_dragon()
            batch_size = _LOCAL_BATCH_SIZE if local else _api_batch_size(self.model_name)
            wait_s = 0.0 if local else _batch_wait()
            for start in range(0, len(miss_idx), batch_size):
                batch_ids = miss_idx[start : start + batch_size]
                batch = [cleaned[i] for i in batch_ids]
                raw = (
                    self._embed_batch_dragon(batch, role=role)
                    if local
                    else self._embed_batch_api(batch)
                )
                encoded = (
                    _l2_normalize(raw)
                    if self.normalization == L2_NORMALIZATION
                    else np.asarray(raw, dtype=np.float32)
                )
                for j, i in enumerate(batch_ids):
                    for position in missing_positions[cleaned[i]]:
                        out[position] = encoded[j]
                if text_cache is not None:
                    text_cache.set_many(
                        batch, self.model_name, role, encoded
                    )
                done = min(start + len(batch_ids), len(miss_idx))
                if show_progress:
                    print(
                        f"  embedded misses {done}/{len(miss_idx)}",
                        flush=True,
                    )
                if wait_s > 0 and done < len(miss_idx):
                    time.sleep(wait_s)
            if text_cache is not None:
                text_cache.flush()

        return np.stack(
            [np.asarray(v, dtype=np.float32) for v in out], axis=0
        ).astype(np.float32)

    def _embed_query(self, query: str) -> np.ndarray:
        text = str(query or "")
        role = embedding_query_role(self.model_name)
        if self._query_cache is not None:
            hit = self._query_cache.get(text, self.model_name, role)
            if hit is not None:
                return np.asarray(hit, dtype=np.float32).reshape(-1)
            if self.strict_query_cache:
                raise RuntimeError("strict query embedding artifact miss")
        cache = self._get_text_cache() if self.use_text_cache else None
        if cache is not None:
            hit = cache.get(text, self.model_name, role)
            if hit is not None:
                return hit
        q = self._embed_texts([text], role=role, text_cache=cache)[0]
        if not self._is_dragon():
            wait_s = _batch_wait()
            if wait_s > 0:
                time.sleep(min(wait_s, 0.35))
        return q

    def _seed_text_cache(
        self,
        texts: Sequence[str],
        text_cache: TextEmbeddingCache,
        *,
        role: str = "context",
    ) -> None:
        """Copy index vectors into the shared text cache (misses only)."""
        if (
            self.vectors.size == 0
            or len(texts) != len(self.memory_ids)
            or len(texts) != int(self.vectors.shape[0])
        ):
            return
        miss_texts: List[str] = []
        miss_vecs: List[np.ndarray] = []
        for text, vec in zip(texts, self.vectors):
            if text_cache.get(text, self.model_name, role) is None:
                miss_texts.append(str(text))
                miss_vecs.append(np.asarray(vec, dtype=np.float32))
        if not miss_texts:
            return
        text_cache.set_many(
            miss_texts, self.model_name, role, np.stack(miss_vecs, axis=0)
        )
        text_cache.flush()

    def matches(
        self,
        *,
        model_name: str,
        normalization: str = L2_NORMALIZATION,
        memory_ids: Sequence[str],
        text_digests: Sequence[str],
    ) -> bool:
        return (
            self.model_name == model_name
            and self.normalization == normalization
            and self.memory_ids == list(memory_ids)
            and self.text_digests == list(text_digests)
            and len(self.text_digests) == len(self.memory_ids)
            and int(self.vectors.shape[0]) == len(self.memory_ids)
        )

    @classmethod
    def build(
        cls,
        graph: EMGraph,
        *,
        model_name: str = DEFAULT_MODEL,
        normalization: str = L2_NORMALIZATION,
        cache_path: Optional[str] = None,
        text_cache: Optional[TextEmbeddingCache] = None,
        query_cache: Any = None,
        strict_query_cache: bool = False,
        use_text_cache: bool = True,
    ) -> "MemoryEmbeddingIndex":
        if normalization not in SUPPORTED_NORMALIZATIONS:
            raise ValueError(
                f"unsupported embedding normalization {normalization!r}"
            )
        if normalization != L2_NORMALIZATION and text_cache is not None:
            raise ValueError(
                "non-L2 embedding protocols cannot use the shared text cache"
            )
        if normalization != L2_NORMALIZATION and use_text_cache:
            raise ValueError(
                "non-L2 embedding protocols require use_text_cache=False"
            )
        memories = sorted(graph.memories.values(), key=lambda m: m.id)
        texts = [memory_search_text(m) or m.dia_id for m in memories]
        memory_ids = [m.id for m in memories]
        digests = [text_digest(t) for t in texts]
        shared_cache = text_cache
        if shared_cache is None and use_text_cache:
            shared_cache = TextEmbeddingCache()

        if cache_path and Path(cache_path).exists():
            loaded = cls.load(cache_path)
            if loaded is not None and loaded.matches(
                model_name=model_name,
                normalization=normalization,
                memory_ids=memory_ids,
                text_digests=digests,
            ):
                loaded.use_text_cache = use_text_cache
                loaded._text_cache = shared_cache
                loaded._query_cache = query_cache
                loaded.strict_query_cache = bool(strict_query_cache)
                if shared_cache is not None:
                    loaded._seed_text_cache(texts, shared_cache, role="context")
                print(f"Reusing embedding cache {cache_path}", flush=True)
                return loaded
            raise ValueError(
                f"embedding cache identity mismatch at {cache_path}; "
                "refusing to overwrite an existing index"
            )

        print(f"Embedding {len(texts)} memories with {model_name} ...", flush=True)
        index = cls(
            memory_ids=memory_ids,
            vectors=np.zeros((0, 0), dtype=np.float32),
            model_name=model_name,
            text_digests=digests,
            normalization=normalization,
            use_text_cache=use_text_cache,
            _text_cache=shared_cache,
            _query_cache=query_cache,
            strict_query_cache=bool(strict_query_cache),
        )
        index.vectors = index._embed_texts(
            texts,
            role="context",
            show_progress=True,
            text_cache=shared_cache,
        )
        if cache_path:
            index.save(cache_path)
            print(f"wrote embedding cache {cache_path}", flush=True)
        return index

    def save(self, path: str) -> None:
        if len(self.text_digests) != len(self.memory_ids):
            raise ValueError("text_digests must align with memory_ids")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            format_version=np.array(_INDEX_FORMAT_VERSION),
            memory_ids=np.array(self.memory_ids, dtype=object),
            vectors=self.vectors,
            model_name=np.array(self.model_name),
            text_digests=np.array(self.text_digests, dtype=object),
            normalization=np.array(self.normalization),
        )

    @classmethod
    def load(cls, path: str) -> Optional["MemoryEmbeddingIndex"]:
        """Load a v2 index snapshot; return None if format is unsupported."""
        try:
            data = np.load(path, allow_pickle=True)
        except Exception as exc:
            print(f"Warning: failed to load embedding index {path}: {exc}")
            return None
        version = (
            str(data["format_version"])
            if "format_version" in data.files
            else ""
        )
        if version not in {
            _LEGACY_INDEX_FORMAT_VERSION,
            _INDEX_FORMAT_VERSION,
        }:
            print(
                f"Warning: unsupported embedding index format "
                f"{version!r} at {path} "
                f"(want {_LEGACY_INDEX_FORMAT_VERSION} or "
                f"{_INDEX_FORMAT_VERSION})",
                flush=True,
            )
            return None
        if "text_digests" not in data.files:
            print(
                f"Warning: embedding index missing text_digests: {path}",
                flush=True,
            )
            return None
        memory_ids = [str(x) for x in data["memory_ids"].tolist()]
        digests = [str(x) for x in data["text_digests"].tolist()]
        normalization = (
            str(data["normalization"])
            if "normalization" in data.files
            else L2_NORMALIZATION
        )
        return cls(
            memory_ids=memory_ids,
            vectors=np.asarray(data["vectors"], dtype=np.float32),
            model_name=str(data["model_name"]),
            text_digests=digests,
            normalization=normalization,
        )

    def scores(
        self,
        query: str,
        memory_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, float]:
        """Dot products under the index's bound vector protocol."""
        q = self._embed_query(query)

        if memory_ids is None:
            target_ids = self.memory_ids
            mat = self.vectors
        else:
            allowed = {str(mid) for mid in memory_ids}
            if not allowed:
                return {}
            id_to_idx = {mid: i for i, mid in enumerate(self.memory_ids)}
            idxs = [id_to_idx[mid] for mid in allowed if mid in id_to_idx]
            if not idxs:
                return {}
            target_ids = [self.memory_ids[i] for i in idxs]
            mat = self.vectors[np.asarray(idxs, dtype=np.int64)]

        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            sims = mat @ q
        sims = np.nan_to_num(sims, nan=0.0, posinf=0.0, neginf=0.0)
        return {
            mid: float(sim)
            for mid, sim in zip(target_ids, sims)
        }

    def embedding_usage(self) -> Dict[str, int]:
        return {
            "request_count": int(self._embedding_request_count),
            "input_tokens": int(self._embedding_input_tokens),
        }
