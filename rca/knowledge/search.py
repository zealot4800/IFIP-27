"""Hybrid text search over the knowledge base: BM25 and dense vectors, then a reranker.

Embedders (--embedder):
  ollama:bge-m3                Ollama, the default (`ollama pull bge-m3`)
  st:BAAI/bge-m3               sentence-transformers
  none                         BM25 only
Rerankers (--reranker):
  st:BAAI/bge-reranker-v2-m3   sentence-transformers, the default
  none                         keep the hybrid order
"""
import hashlib
import json
import math
import os
import re
import urllib.request
from collections import Counter

import numpy as np

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
TOKEN = re.compile(r"[a-z0-9]+(?:[._:/-][a-z0-9]+)*")


def tokens(text):
    """Lower-case words; snake_case, dotted and similar names also count as their parts."""
    out = []
    for t in TOKEN.findall(text.lower()):
        out.append(t)
        parts = [p for p in re.split(r"[_.:/-]", t) if p]
        if len(parts) > 1:
            out += parts
    return out


class BM25:
    def __init__(self, docs, k1=1.4, b=0.75):
        self.k1, self.b = k1, b
        self.counts = [Counter(tokens(d)) for d in docs]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.mean_length = sum(self.lengths) / max(1, len(docs))
        in_docs = Counter(w for c in self.counts for w in c)
        self.idf = {w: math.log(1 + (len(docs) - n + 0.5) / (n + 0.5)) for w, n in in_docs.items()}

    def score(self, words, i):
        """Score of document i for a query given as a Counter of tokens."""
        counts, total = self.counts[i], 0.0
        norm = self.k1 * (1 - self.b + self.b * self.lengths[i] / self.mean_length)
        for w in words:
            if w in counts:
                total += self.idf[w] * counts[w] * (self.k1 + 1) / (counts[w] + norm)
        return total


# ---------------------------------------------------------------- models
class OllamaEmbedder:
    def __init__(self, model):
        self.name, self.model = f"ollama:{model}", model

    def embed(self, texts):
        rows = []
        for i in range(0, len(texts), 32):
            body = json.dumps({"model": self.model, "input": texts[i:i + 32], "truncate": True}).encode()
            request = urllib.request.Request(OLLAMA_URL + "/api/embed", body, {"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=600) as r:
                rows += json.loads(r.read())["embeddings"]
        m = np.asarray(rows, dtype=np.float32)
        return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)


class STEmbedder:
    def __init__(self, model, device=None):
        from sentence_transformers import SentenceTransformer
        self.name, self.model = f"st:{model}", _load(SentenceTransformer, model, device=device)

    def embed(self, texts):
        return np.asarray(self.model.encode(texts, normalize_embeddings=True, batch_size=16), dtype=np.float32)


class STReranker:
    def __init__(self, model, device=None):
        from sentence_transformers import CrossEncoder
        self.model = _load(CrossEncoder, model, device=device, max_length=1024)

    def score(self, query, docs):
        return [float(s) for s in self.model.predict([(query, d) for d in docs], batch_size=8)]


def _load(cls, model, **options):
    """Load a downloaded model without asking the Hugging Face server; download it the first time."""
    try:
        return cls(model, local_files_only=True, **options)
    except OSError:
        return cls(model, **options)


def make_embedder(spec, device=None):
    kind, _, model = spec.partition(":")
    if spec == "none":
        return None
    if kind == "ollama" and model:
        return OllamaEmbedder(model)
    if kind == "st" and model:
        return STEmbedder(model, device)
    raise SystemExit(f"unknown embedder {spec!r} (ollama:MODEL, st:MODEL or none)")


def make_reranker(spec, device=None):
    kind, _, model = spec.partition(":")
    if spec == "none":
        return None
    if kind == "st" and model:
        return STReranker(model, device)
    raise SystemExit(f"unknown reranker {spec!r} (st:MODEL or none)")


def embed_cached(embedder, texts, folder):
    """One row per text. The vectors are kept in folder, so only new or changed texts are embedded."""
    path = os.path.join(folder, f"emb_{re.sub('[^A-Za-z0-9_.-]+', '_', embedder.name)}.npz")
    known = {}
    if os.path.exists(path):
        with np.load(path) as stored:
            known = dict(stored)
    hashes = [hashlib.sha1(t.encode()).hexdigest()[:16] for t in texts]
    missing = {h: t for h, t in zip(hashes, texts) if h not in known}
    if missing:
        known.update(zip(missing, embedder.embed(list(missing.values()))))
        os.makedirs(folder, exist_ok=True)
        np.savez(path, **{h: known[h] for h in hashes})
    return np.stack([known[h] for h in hashes])


# ---------------------------------------------------------------- search
def fuse(rankings, k=60):
    """Reciprocal rank fusion of several ranked lists."""
    score = Counter()
    for ranking in rankings:
        for position, i in enumerate(ranking, 1):
            score[i] += 1.0 / (k + position)
    return sorted(score, key=lambda i: (-score[i], i))


class Searcher:
    """Finds the best of some candidate chunks for a query."""
    POOL = 20  # candidates handed to the reranker

    def __init__(self, keys, texts, embedder=None, reranker=None, folder=None):
        """keys: what each chunk is matched on; texts: what the reranker and the model read."""
        self.texts, self.embedder, self.reranker = texts, embedder, reranker
        self.bm25 = BM25(keys)
        self.vectors = embed_cached(embedder, keys, folder) if embedder else None

    def search(self, query, candidates, k):
        """The k best candidates (chunk numbers), best first."""
        if not candidates or k <= 0:
            return []
        words = Counter(tokens(query))
        bm25 = {i: self.bm25.score(words, i) for i in candidates}
        rankings = [sorted(candidates, key=lambda i: (-bm25[i], i))]
        if self.embedder:
            similarity = self.vectors[candidates] @ self.embedder.embed([query])[0]
            rankings.append([candidates[j] for j in np.argsort(-similarity, kind="stable")])
        best = fuse(rankings)[:max(self.POOL, k)]
        if self.reranker and len(best) > 1:
            score = dict(zip(best, self.reranker.score(query, [self.texts[i] for i in best])))
            best.sort(key=lambda i: (-score[i], i))
        return best[:k]
