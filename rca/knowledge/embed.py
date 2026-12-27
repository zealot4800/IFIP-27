"""Text search pieces for the knowledge base: BM25, dense embedders, rerankers.

Embedders (pass as --embedder):
  ollama:bge-m3          Ollama's /api/embed (default on the GPU box; `ollama pull bge-m3`)
  st:BAAI/bge-m3         sentence-transformers, on CUDA if available, else CPU
  hash                   hashed bag of words and bigrams, no model (tests, fallback)
  none                   BM25 only

Rerankers (pass as --reranker):
  st:BAAI/bge-reranker-v2-m3   sentence-transformers CrossEncoder
  none                         keep the hybrid order

Everything is deterministic for a given model, so cached embeddings are reused
by (embedder name, text hash).
"""
import hashlib
import json
import math
import os
import re
import urllib.request
from collections import Counter

import numpy as np

TOKEN = re.compile(r"[a-z0-9]+(?:[._:/-][a-z0-9]+)*")


def tokens(text):
    out = []
    for t in TOKEN.findall(text.lower()):
        out.append(t)
        # also index the parts of snake_case and dotted names
        if any(c in t for c in "_.:/-"):
            out += [p for p in re.split(r"[_.:/-]", t) if p]
    return out


class BM25:
    def __init__(self, docs, k1=1.4, b=0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(tokens(d)) for d in docs]
        self.len = [sum(t.values()) for t in self.tf]
        self.avg = sum(self.len) / max(1, len(self.len))
        df = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(docs)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}

    def scores(self, query, idx=None):
        q = Counter(tokens(query))
        idx = range(len(self.tf)) if idx is None else idx
        out = {}
        for i in idx:
            tf, L, s = self.tf[i], self.len[i], 0.0
            for w, qn in q.items():
                f = tf.get(w)
                if not f:
                    continue
                s += self.idf.get(w, 0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * L / self.avg))
            out[i] = s
        return out


# ---------------------------------------------------------------- embedders
class HashEmbedder:
    """Hashed unigrams and bigrams, L2-normalised. Needs no model; for tests."""
    name = "hash"

    def __init__(self, dim=2048):
        self.dim = dim

    def embed(self, texts):
        M = np.zeros((len(texts), self.dim), dtype=np.float32)
        for r, t in enumerate(texts):
            tk = tokens(t)
            for g in tk + [a + " " + b for a, b in zip(tk, tk[1:])]:
                h = int(hashlib.md5(g.encode()).hexdigest()[:8], 16)
                M[r, h % self.dim] += 1.0 if (h >> 31) & 1 else -1.0
        n = np.linalg.norm(M, axis=1, keepdims=True)
        return M / np.maximum(n, 1e-9)


class OllamaEmbedder:
    def __init__(self, model, base_url, timeout=600, batch=32):
        self.name = f"ollama:{model}"
        self.model, self.url, self.timeout, self.batch = model, base_url.rstrip("/"), timeout, batch

    def embed(self, texts):
        out = []
        for i in range(0, len(texts), self.batch):
            body = json.dumps({"model": self.model, "input": texts[i:i + self.batch],
                               "truncate": True}).encode()
            req = urllib.request.Request(self.url + "/api/embed", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out += json.loads(r.read())["embeddings"]
        M = np.asarray(out, dtype=np.float32)
        n = np.linalg.norm(M, axis=1, keepdims=True)
        return M / np.maximum(n, 1e-9)


class STEmbedder:
    def __init__(self, model, device=None):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise SystemExit("embedder st:... needs `pip install sentence-transformers` "
                             "(or use --embedder ollama:bge-m3)") from e
        self.name = f"st:{model}"
        self.m = SentenceTransformer(model, device=device)

    def embed(self, texts):
        return np.asarray(self.m.encode(texts, normalize_embeddings=True, batch_size=16),
                          dtype=np.float32)


def make_embedder(spec, base_url="http://localhost:11434", device=None):
    if not spec or spec == "none":
        return None
    if spec == "hash":
        return HashEmbedder()
    kind, _, model = spec.partition(":")
    if kind == "ollama":
        return OllamaEmbedder(model, base_url)
    if kind == "st":
        return STEmbedder(model, device)
    raise SystemExit(f"unknown embedder {spec!r} (ollama:MODEL, st:MODEL, hash or none)")


class STReranker:
    def __init__(self, model, device=None, max_length=1024):
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as e:
            raise SystemExit("reranker st:... needs `pip install sentence-transformers` "
                             "(or pass --reranker none)") from e
        self.name = f"st:{model}"
        self.m = CrossEncoder(model, device=device, max_length=max_length)

    def score(self, query, docs):
        if not docs:
            return []
        return [float(s) for s in self.m.predict([(query, d) for d in docs], batch_size=8)]


def make_reranker(spec, device=None):
    if not spec or spec == "none":
        return None
    kind, _, model = spec.partition(":")
    if kind == "st":
        return STReranker(model, device)
    raise SystemExit(f"unknown reranker {spec!r} (st:MODEL or none)")


def text_hash(t):
    return hashlib.sha1(t.encode()).hexdigest()[:16]


class EmbeddingCache:
    """Embeddings on disk, keyed by embedder name and text hash."""

    def __init__(self, folder, embedder):
        self.e = embedder
        self.path = None
        self.mem = {}
        if folder and embedder:
            os.makedirs(folder, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", embedder.name)
            self.path = os.path.join(folder, f"emb_{safe}.npz")
            if os.path.exists(self.path):
                z = np.load(self.path)
                self.mem = {k: z[k] for k in z.files}

    def get(self, texts):
        need = [t for t in dict.fromkeys(texts) if text_hash(t) not in self.mem]
        if need:
            for t, v in zip(need, self.e.embed(need)):
                self.mem[text_hash(t)] = v
            if self.path:
                np.savez(self.path, **self.mem)
        return np.stack([self.mem[text_hash(t)] for t in texts]) if texts else np.zeros((0, 1))


def rrf(rankings, k=60):
    """Reciprocal rank fusion of several ranked lists of ids."""
    s = Counter()
    for r in rankings:
        for pos, i in enumerate(r):
            s[i] += 1.0 / (k + pos + 1)
    return [i for i, _ in sorted(s.items(), key=lambda x: (-x[1], x[0]))]
