"""LLM backends with JSON-schema output, and the diagnosis schema.

  --llm ollama        Ollama /api/chat (default: http://localhost:11434, qwen3:8b)
  --llm openai        any OpenAI-compatible /v1/chat/completions endpoint (API
                      models, vLLM, llama.cpp server); key from $OPENAI_API_KEY
                      or the variable named by --api-key-env
  --llm mock          deterministic stand-in that reads the prompt; for testing
                      the plumbing only, its scores mean nothing

Every call returns the text plus token counts and timings as the server
reports them (Ollama: prompt_eval_count / eval_count and durations).
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

from ..incident import ALL_CLASSES, root_layer

LAYERS = ["L2", "L3", "L2/L3", "-"]


def diagnosis_schema(max_steps=8):
    return {
        "type": "object",
        "properties": {
            "chain": {"type": "array", "maxItems": max_steps, "items": {
                "type": "object",
                "properties": {"step": {"type": "string"},
                               "evidence": {"type": "array", "items": {"type": "string"}}},
                "required": ["step", "evidence"]}},
            "fault": {"type": "string", "enum": ALL_CLASSES},
            "layer": {"type": "string", "enum": LAYERS},
            "locations": {"type": "array", "maxItems": 3, "items": {
                "type": "object",
                "properties": {"device": {"type": "string"}, "iface": {"type": "string"}},
                "required": ["device", "iface"]}},
            "fix": {"type": "array", "maxItems": 6, "items": {"type": "string"}},
            "checks": {"type": "array", "maxItems": 6, "items": {"type": "string"}},
        },
        "required": ["chain", "fault", "layer", "locations", "fix", "checks"],
    }


def parse_json(text):
    """The first JSON object in text, tolerating code fences and think blocks."""
    if text is None:
        return None, "empty response"
    t = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t).strip()
    try:
        return json.loads(t), None
    except ValueError:
        pass
    start = t.find("{")
    while start >= 0:
        depth, ins, esc = 0, False, False
        for j in range(start, len(t)):
            c = t[j]
            if ins:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    ins = False
            elif c == '"':
                ins = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:j + 1]), None
                    except ValueError:
                        break
        start = t.find("{", start + 1)
    return None, "no JSON object in the response"


def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{url}: HTTP {e.code}: {e.read()[:500]!r}") from e


class OllamaChat:
    kind = "ollama"

    def __init__(self, base_url="http://localhost:11434", model="qwen3:8b", num_ctx=32768,
                 num_predict=2048, think=False, keep_alive="30m", timeout=1800):
        self.url = base_url.rstrip("/")
        self.model, self.num_ctx, self.num_predict = model, num_ctx, num_predict
        self.think, self.keep_alive, self.timeout = think, keep_alive, timeout
        self.name = f"ollama:{model}"

    def chat(self, messages, schema=None, seed=0, temperature=0.0, num_predict=None):
        msgs = [dict(m) for m in messages]
        if self.think is False and "qwen3" in self.model.lower():
            # Qwen3's soft switch, for Ollama versions that ignore "think"
            msgs[-1]["content"] = msgs[-1]["content"] + "\n/no_think"
        body = {"model": self.model, "messages": msgs, "stream": False,
                "options": {"temperature": temperature, "seed": seed, "num_ctx": self.num_ctx,
                            "num_predict": num_predict or self.num_predict},
                "keep_alive": self.keep_alive}
        if schema is not None:
            body["format"] = schema
        if self.think is not None:
            body["think"] = bool(self.think)
        t = time.time()
        try:
            r = _post(self.url + "/api/chat", body, {}, self.timeout)
        except RuntimeError as e:
            if "think" not in str(e).lower() or "think" not in body:
                raise
            body.pop("think")  # older Ollama or a model without a thinking switch
            r = _post(self.url + "/api/chat", body, {}, self.timeout)
        wall = time.time() - t
        msg = r.get("message") or {}
        ns = 1e9
        return {"content": msg.get("content", ""), "thinking": msg.get("thinking"),
                "prompt_tokens": r.get("prompt_eval_count"), "completion_tokens": r.get("eval_count"),
                "latency_s": round(wall, 3),
                "prefill_s": round((r.get("prompt_eval_duration") or 0) / ns, 3),
                "decode_s": round((r.get("eval_duration") or 0) / ns, 3),
                "load_s": round((r.get("load_duration") or 0) / ns, 3),
                "done_reason": r.get("done_reason"), "model": r.get("model", self.model),
                "num_ctx": self.num_ctx}


class OpenAIChat:
    kind = "openai"

    def __init__(self, base_url="https://api.openai.com/v1", model="gpt-4.1", api_key_env="OPENAI_API_KEY",
                 max_tokens=2048, timeout=600, num_ctx=None):
        self.url = base_url.rstrip("/")
        self.model, self.max_tokens, self.timeout = model, max_tokens, timeout
        self.key = os.environ.get(api_key_env, "")
        self.name = f"openai:{model}"
        self.num_ctx = num_ctx

    def chat(self, messages, schema=None, seed=0, temperature=0.0, num_predict=None):
        body = {"model": self.model, "messages": messages, "temperature": temperature,
                "seed": seed, "max_tokens": num_predict or self.max_tokens}
        if schema is not None:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "diagnosis", "schema": schema}}
        hdr = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        t = time.time()
        r = _post(self.url + "/chat/completions", body, hdr, self.timeout)
        wall = time.time() - t
        u = r.get("usage") or {}
        ch = (r.get("choices") or [{}])[0]
        return {"content": (ch.get("message") or {}).get("content", ""), "thinking": None,
                "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                "latency_s": round(wall, 3), "prefill_s": None, "decode_s": None, "load_s": None,
                "done_reason": ch.get("finish_reason"), "model": r.get("model", self.model),
                "num_ctx": self.num_ctx}


# ---------------------------------------------------------------- mock
MOCK_MAP = [  # (signal, fault) in priority order: a crude stand-in, not a method
    ("flow_added", "bad_flow_rule"), ("mtu", "mtu_mismatch"), ("log_ospf_mtu_mismatch", "mtu_mismatch"),
    ("log_ospf_hello_mismatch", "ospf_timer_mismatch"), ("log_ospf_dead_mismatch", "ospf_timer_mismatch"),
    ("log_ospf_area_mismatch", "ospf_area_mismatch"), ("route_connected_changed", "ip_subnet_mismatch"),
    ("log_bgp_bad_open", "bgp_session_failure"), ("link_flaps", "link_flap"),
    ("link_admin_down", "link_down"), ("of_port_event", "link_down"), ("lldp_unidirectional", "unidirectional_link"),
    ("path_loop", "routing_loop"), ("route_blackhole", "static_route_blackhole"),
    ("route_static_added", "static_route_blackhole"), ("arp_static_entry", "wrong_arp_entry"),
    ("mac_vlan_changed", "vlan_mismatch"), ("arp_mac_changed", "duplicate_ip"),
    ("sw_port_rx_collapse", "l2_loop"), ("mac_move", "l2_loop"), ("if_errors", "degraded_link"),
    ("if_rx_stopped", "unidirectional_link"), ("path_stops_at", "acl_drop"), ("probe_loss", "acl_drop"),
]


class MockChat:
    """Reads the evidence lines in the prompt and answers like a weak model.

    hallucinate=True makes the first answer of each conversation cite a
    non-existent ID and a far-away device, to exercise the grounding loop.
    """
    kind = "mock"

    def __init__(self, hallucinate=False, **_):
        self.name = "mock"
        self.hallucinate = hallucinate
        self.num_ctx = 32768

    def chat(self, messages, schema=None, seed=0, temperature=0.0, num_predict=None):
        t = time.time()
        user = messages[1]["content"] if len(messages) > 1 else messages[-1]["content"]
        recs = []
        sect = user.split("Evidence records:", 1)[-1].split("\n\n", 1)[0] if "Evidence records:" in user else ""
        for line in sect.splitlines():
            line = line.strip()
            if line.startswith('{"id":"E'):
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
        by = {}
        for r in recs:
            by.setdefault(r["signal"], []).append(r)
        fault, hit = "normal", []
        for sig, f in MOCK_MAP:
            hs = [r for r in by.get(sig, []) if r.get("severity", 0) >= 0.6]
            if hs:
                fault, hit = f, hs
                break
        if not recs:  # raw telemetry prompt (LLM-direct)
            m = re.search(r'"mtu":(1[0-4]\d\d)\b', user)
            fault = "mtu_mismatch" if m else "normal"
        chain, locs = [], []
        if fault != "normal" and hit:
            r = hit[0]
            chain.append({"step": f"{r['signal']} on {r['device']} {r.get('iface') or ''}".strip(),
                          "evidence": [x["id"] for x in hit[:3]]})
            others = [x for x in recs if x["id"] not in {h["id"] for h in hit} and x.get("severity", 0) >= 0.6]
            if others:
                chain.append({"step": f"consequence: {others[0]['signal']} on {others[0]['device']}",
                              "evidence": [others[0]["id"]]})
            locs = [{"device": x["device"], "iface": x.get("iface") or ""} for x in hit[:3]]
        n_assist = sum(1 for m in messages if m["role"] == "assistant")
        if self.hallucinate and n_assist == 0 and chain:
            chain.append({"step": "the fault also affects h99 via 10.99.99.99", "evidence": ["E999"]})
        out = {"chain": chain, "fault": fault, "layer": "-", "locations": locs,
               "fix": [f"revert the change on {locs[0]['device']}"] if locs else [],
               "checks": ["ping mesh 0% loss"] if locs else []}
        out["layer"] = root_layer(fault) if fault != "normal" else "-"
        content = json.dumps(out)
        ptoks = sum(len(m["content"]) for m in messages) // 4
        return {"content": content, "thinking": None, "prompt_tokens": ptoks,
                "completion_tokens": len(content) // 4, "latency_s": round(time.time() - t, 4),
                "prefill_s": None, "decode_s": None, "load_s": None, "done_reason": "stop",
                "model": "mock", "num_ctx": self.num_ctx}


def make_llm(kind, base_url=None, model=None, num_ctx=32768, think=False, api_key_env="OPENAI_API_KEY",
             num_predict=2048, hallucinate=False):
    if kind == "ollama":
        return OllamaChat(base_url or "http://localhost:11434", model or "qwen3:8b", num_ctx=num_ctx,
                          num_predict=num_predict, think=think)
    if kind == "openai":
        return OpenAIChat(base_url or "https://api.openai.com/v1", model or "gpt-4.1",
                          api_key_env=api_key_env, max_tokens=num_predict, num_ctx=num_ctx)
    if kind == "mock":
        return MockChat(hallucinate=hallucinate)
    raise SystemExit(f"unknown --llm {kind!r} (ollama, openai or mock)")
