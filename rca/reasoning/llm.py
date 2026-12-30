"""The model: clients that answer with JSON, and the shape of a diagnosis.

  --llm ollama    a local Ollama server (default, with qwen3:8b)
  --llm openai    any server with the OpenAI API: OpenAI itself, vLLM, llama.cpp;
                  the key comes from $OPENAI_API_KEY
  --llm mock      a stand-in that needs no GPU, to test an installation; its answers mean nothing

chat() returns the text with the token counts and timings the server reports.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

from ..incident import CATALOGUE
from ..knowledge.search import OLLAMA_URL
from .mock import MockChat

DEFAULT_MODEL = {"ollama": "qwen3:8b", "openai": "gpt-4.1", "mock": "mock"}
MAX_ANSWER = 2048  # tokens


def diagnosis_schema():
    def list_of(items, **limits):
        return {"type": "array", "items": items, **limits}

    def record(**fields):
        return {"type": "object", "properties": fields, "required": list(fields)}
    text = {"type": "string"}
    return record(
        chain=list_of(record(step=text, evidence=list_of(text)), maxItems=8),
        fault={"type": "string", "enum": list(CATALOGUE)},
        layer={"type": "string", "enum": ["L2", "L3", "L2/L3", "-"]},
        locations=list_of(record(device=text, iface=text), maxItems=3),
        fix=list_of(text, maxItems=6),
        checks=list_of(text, maxItems=6))


def parse_json(text):
    """(the diagnosis in an answer, None) or (None, error). Tolerates text around the JSON."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    start = text.find("{")
    while start >= 0:
        try:
            found = json.JSONDecoder().raw_decode(text, start)[0]
        except ValueError:
            found = {}
        if "fault" in found:  # not a fragment of an answer that was cut short
            return found, None
        start = text.find("{", start + 1)
    return None, "no JSON diagnosis in the answer"


def _post(url, body, timeout, **headers):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{url}: HTTP {e.code}: {e.read()[:500].decode(errors='replace')}") from e


class OllamaChat:
    def __init__(self, url, model, think, num_ctx):
        self.url, self.model, self.think, self.num_ctx = url, model, think, num_ctx

    def chat(self, messages, schema, seed=0):
        if not self.think and "qwen3" in self.model.lower():
            # Qwen3's own switch, for Ollama versions that ignore "think"
            messages = messages[:-1] + [{**messages[-1], "content": messages[-1]["content"] + "\n/no_think"}]
        started = time.time()
        r = _post(self.url + "/api/chat", timeout=1800, body={
            "model": self.model, "messages": messages, "stream": False, "format": schema, "think": self.think,
            "keep_alive": "30m", "options": {"temperature": 0.0, "seed": seed, "num_ctx": self.num_ctx,
                                             "num_predict": MAX_ANSWER}})

        def seconds(key):
            return round((r.get(key) or 0) / 1e9, 3)
        return {"content": r["message"].get("content", ""),
                "prompt_tokens": r.get("prompt_eval_count"), "completion_tokens": r.get("eval_count"),
                "latency_s": round(time.time() - started, 3), "load_s": seconds("load_duration"),
                "prefill_s": seconds("prompt_eval_duration"), "decode_s": seconds("eval_duration"),
                "truncated": r.get("done_reason") == "length",
                "overflow": (r.get("prompt_eval_count") or 0) >= self.num_ctx - 8}


class OpenAIChat:
    def __init__(self, url, model):
        self.url, self.model = url, model

    def chat(self, messages, schema, seed=0):
        key = os.environ.get("OPENAI_API_KEY")
        started = time.time()
        r = _post(self.url + "/chat/completions", timeout=600, body={
            "model": self.model, "messages": messages, "temperature": 0.0, "seed": seed, "max_tokens": MAX_ANSWER,
            "response_format": {"type": "json_schema", "json_schema": {"name": "diagnosis", "schema": schema}}},
            **({"Authorization": f"Bearer {key}"} if key else {}))
        choice, usage = r["choices"][0], r.get("usage") or {}
        return {"content": choice["message"].get("content") or "",
                "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                "latency_s": round(time.time() - started, 3), "truncated": choice.get("finish_reason") == "length"}


def make_llm(kind, url=None, model=None, think=False, num_ctx=32768):
    model = model or DEFAULT_MODEL[kind]
    if kind == "ollama":
        return OllamaChat((url or OLLAMA_URL).rstrip("/"), model, think, num_ctx)
    if kind == "openai":
        return OpenAIChat((url or "https://api.openai.com/v1").rstrip("/"), model)
    return MockChat()
