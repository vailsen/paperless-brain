"""Text → vectors, for every collection. The only place an embedding model runs.

Chroma no longer embeds anything: every collection is opened without an
embedding function and `ChromaClient` hands it the vectors computed here. That
is what lets one model run on the server's CPU or behind a remote endpoint, and
what keeps Chroma from loading a model of its own next to ours.

**As few local models in RAM as the work needs.** A sentence-transformers
model is 2–3 GB in fp32. Loading a model drops every other one except the
pinned (`set_pinned`: the active model, and one whose index is being built on
this CPU while the active one keeps serving search). The admin's comparison
loads *exclusively* — one model at a time, the other cleared — and the active
model is loaded again afterwards.

**The query side carries the model's instruction, passages are embedded as
they are.** e5-instruct and Qwen3-Embedding both want an instruction before a
query and nothing before a passage; the prompt is per model
(`embedding_registry`), seeded by `default_query_prompt`.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

E5_INSTRUCT_QUERY = (
    "Instruct: Given a search query, retrieve relevant passages that answer the query\nQuery: "
)
# Qwen3-Embedding's own `query` prompt (config_sentence_transformers.json).
QWEN3_QUERY = (
    "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"
)

REMOTE_BATCH = 32
REMOTE_TIMEOUT_S = 120.0


class EmbeddingError(RuntimeError):
    """The model could not be loaded or the endpoint did not answer."""


def default_query_prompt(model_name: str) -> str:
    n = (model_name or "").lower()
    if "e5" in n and "instruct" in n:
        return E5_INSTRUCT_QUERY
    if "qwen" in n and "embed" in n:
        return QWEN3_QUERY
    return ""


# ── Local models (sentence-transformers, CPU) ─────────────────────────────────

_slot_lock = threading.Lock()
_models: dict[str, object] = {}   # name → loaded SentenceTransformer
_load_s: dict[str, float] = {}
_pinned: set[str] = set()         # the active model; one being built locally


def set_pinned(names: set[str]) -> None:
    """Models that stay loaded while another one is loaded (`embedding_registry`
    keeps this to the active model, plus a model whose index is being built
    locally — that build and the live search need both)."""
    _pinned.clear()
    _pinned.update(n for n in names if n)


def _free() -> None:
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def _load(name: str, exclusive: bool = False):
    """The model `name`, loaded. Every other loaded model that is not pinned is
    dropped first — with `exclusive`, pinned ones too (the comparison: one model
    in RAM at a time, timings without a neighbour)."""
    with _slot_lock:
        drop = [n for n in _models if n != name and (exclusive or n not in _pinned)]
        for n in drop:
            log.info("[embeddings] unloading %s", n)
            _models.pop(n, None)
        if drop:
            _free()
        if name in _models:
            return _models[name]
        from sentence_transformers import SentenceTransformer

        t0 = time.perf_counter()
        try:
            # float32: e5's weights ship as float16, and on a CPU that is ~4×
            # slower (measured on the server: 0.8 s vs ~4 s for a 410-token
            # chunk) for the same vectors (cosine ≥ 0.9998 to the float16 ones).
            import torch

            model = SentenceTransformer(name, device="cpu", model_kwargs={"dtype": torch.float32})
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingError(f"could not load {name}: {exc}") from exc
        _models[name] = model
        _load_s[name] = time.perf_counter() - t0
        log.info("[embeddings] loaded %s in %.1f s", name, _load_s[name])
        return model


def loaded_models() -> list[str]:
    """Local models in RAM right now."""
    return list(_models)


def drop_unpinned() -> None:
    """Free every loaded model that is neither active nor being built."""
    with _slot_lock:
        drop = [n for n in _models if n not in _pinned]
        for n in drop:
            log.info("[embeddings] unloading %s", n)
            _models.pop(n, None)
        if drop:
            _free()


def _is_folder(name: str) -> bool:
    """`name` is the admin's own folder, not a Hugging Face id."""
    import os

    return not name or name.startswith((".", "/", "~")) or os.path.exists(name)


def installed(name: str) -> bool:
    from services import local_install

    return _is_folder(name) or any(
        local_install.snapshot(name, "config.json", f) for f in ("*.safetensors", "*.bin"))


def install(name: str) -> None:
    """Download a model to this server in the background, unless it is here:
    the files sentence-transformers reads, not the repository's other formats."""
    from services import local_install

    if installed(name):
        return

    def _download() -> None:
        from huggingface_hub import HfApi, snapshot_download

        files = HfApi().list_repo_files(name)
        skip = ["onnx/*", "openvino/*", "*.onnx", "*.gguf", "*.h5", "*.ot", "*.msgpack", "*.pdf", "*.png", "*.jpg"]
        if any(f.endswith(".safetensors") and "/" not in f for f in files):
            skip += ["*.bin", "*.pt"]
        snapshot_download(name, ignore_patterns=skip)
        if not installed(name):
            raise RuntimeError("no model that sentence-transformers can read")

    local_install.start(f"embedding:{name}", _download)


def install_status(name: str) -> dict:
    """{"state": "ready" | "running" | "failed" | "missing", "error", "gb"}"""
    from services import local_install

    job = local_install.status(f"embedding:{name}")
    if job["state"] in ("running", "failed"):
        return {**job, "gb": local_install.downloaded_bytes(name) / 1e9}
    return {"state": "ready" if installed(name) else "missing", "error": "", "gb": 0.0}


def delete_local_files(name: str) -> int:
    """Delete a model's downloaded files from this server's Hugging Face cache.
    Returns the bytes freed (0 when nothing was there).

    Only a Hugging Face id is touched — a name that is a path on disk is the
    admin's own folder and stays. A remote endpoint is never touched."""
    if _is_folder(name):
        return 0
    unload(name)
    try:
        from huggingface_hub import scan_cache_dir

        info = scan_cache_dir()
    except Exception:  # noqa: BLE001 — no cache yet, or one it cannot read
        log.warning("[embeddings] model cache not readable, %s not deleted", name, exc_info=True)
        return 0
    revs = [r.commit_hash for repo in info.repos
            if repo.repo_type == "model" and repo.repo_id == name for r in repo.revisions]
    if not revs:
        return 0
    strategy = info.delete_revisions(*revs)
    freed = int(strategy.expected_freed_size or 0)
    strategy.execute()
    log.info("[embeddings] deleted %s from the model cache (%.1f GB)", name, freed / 1e9)
    return freed


def unload(name: str | None = None) -> None:
    """Drop `name` (every model when None) from RAM."""
    with _slot_lock:
        for n in [name] if name else list(_models):
            _models.pop(n, None)
        _free()


MAX_CHUNK_TOKENS = 512
_tokenizers: dict[str, tuple] = {}


def token_budget(name: str) -> tuple:
    """(token count of a text, window) for chunking for model `name`.

    The window is the model's, capped at `MAX_CHUNK_TOKENS`: chunks are stored
    once and copied to every model's index, and a chunk e5 can read whole is a
    good retrieval unit for a model with a longer window too. Only the
    tokenizer is loaded (no weights), from the loaded model when there is one.
    `(None, MAX_CHUNK_TOKENS)` when no tokenizer is available — chunking then
    falls back to its word budget.
    """
    if name in _tokenizers:
        return _tokenizers[name]
    tok, window = None, MAX_CHUNK_TOKENS
    try:
        model = _models.get(name)
        if model is not None:
            tok = model.tokenizer
            window = min(int(model.max_seq_length or window), window)
        else:
            from transformers import AutoTokenizer

            tok = AutoTokenizer.from_pretrained(name)
            window = min(int(getattr(tok, "model_max_length", window) or window), window)
    except Exception:  # noqa: BLE001 — a remote-only name, no network
        log.warning("[embeddings] no tokenizer for %s; chunking by words", name, exc_info=True)
        tok = None
    counter = (lambda t: len(tok(t, add_special_tokens=True, verbose=False)["input_ids"])) if tok else None
    _tokenizers[name] = (counter, window)
    return _tokenizers[name]


class LocalEmbedder:
    kind = "local"

    def __init__(self, name: str, query_prompt: str = "", exclusive: bool = False):
        self.name = name
        self.query_prompt = query_prompt
        self.exclusive = exclusive

    @property
    def key(self) -> str:
        return f"local:{self.name}"

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = _load(self.name, self.exclusive)
        # prompt="": our `query_prompt` is the only instruction. A model whose
        # sentence-transformers config names a default prompt would otherwise
        # get it on every passage too, and on queries twice.
        vecs = model.encode(list(texts), prompt="", batch_size=16, normalize_embeddings=True,
                            convert_to_numpy=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]

    def passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def queries(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self.query_prompt + t for t in texts])

    def warm(self) -> float:
        """Load the model now; seconds it took (0 when it was loaded already)."""
        if self.name in _models and not (
                self.exclusive and any(n != self.name for n in _models)):
            return 0.0
        had = self.name in _models
        _load(self.name, self.exclusive)
        return 0.0 if had else _load_s.get(self.name, 0.0)


# ── Remote endpoints (OpenAI-compatible /v1/embeddings) ───────────────────────


def normalize_base_url(url: str) -> str:
    """`http://host:11434` → `http://host:11434/v1`; a pasted `/embeddings` goes."""
    url = (url or "").strip().rstrip("/")
    if url.endswith("/embeddings"):
        url = url[: -len("/embeddings")]
    if url and urlparse(url).path in ("", "/"):
        url += "/v1"
    return url


class RemoteEmbedder:
    kind = "remote"

    def __init__(self, base_url: str, model: str, api_key: str = "", query_prompt: str = ""):
        self.base_url = normalize_base_url(base_url)
        self.model = model
        self.api_key = api_key
        self.query_prompt = query_prompt

    @property
    def key(self) -> str:
        return f"remote:{self.base_url}|{self.model}"

    def _post(self, texts: list[str]) -> list[list[float]]:
        from services import model_host

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        local = self._on_operator_host()
        if local:
            headers.update(model_host.headers())
        timeout = model_host.read_timeout(REMOTE_TIMEOUT_S) if local else REMOTE_TIMEOUT_S
        try:
            r = httpx.post(f"{self.base_url}/embeddings", headers=headers,
                           json={"model": self.model, "input": texts}, timeout=timeout)
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingError(f"{self.base_url}: {exc}") from exc
        if len(data) != len(texts):
            raise EmbeddingError(f"{self.base_url}: {len(data)} vectors for {len(texts)} texts")
        if local:
            from services import gpu_yield

            gpu_yield.touch()  # the shared local model host is in use
        return [d["embedding"] for d in data]

    def _on_operator_host(self) -> bool:
        """Is this endpoint the operator's local model host (`OLLAMA_SERVER`)?
        Only that one may sit behind a wake-on-request proxy."""
        from config.settings import settings
        from services.model_host import _base

        mine = _base(settings.ollama_server)
        return bool(mine) and _base(self.base_url) == mine

    def _encode(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), REMOTE_BATCH):
            out.extend(self._post(list(texts[i:i + REMOTE_BATCH])))
        return out

    def passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def queries(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self.query_prompt + t for t in texts])

    def warm(self) -> float:
        return 0.0


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0
