"""LLM access with tool use. One interface, three implementations: Anthropic (real), a record/replay cassette on top of it,
and a scripted/rule-based model for the offline sandbox and tests. Messages use Anthropic's block format throughout."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import httpx

from .config import Settings

# USD per million tokens (in, out)
PRICING = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-sonnet-5-6": (2.00, 10.00),
           "claude-opus-5-5": (4.00, 20.00), "claude-opus-5-6": (4.00, 20.00)}
ATTEMPTS = 3
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class LLMError(RuntimeError):
    pass


class LLMNotConfigured(LLMError):
    pass


class BudgetExceeded(LLMError):
    pass


def cost_of(model: str, tin: int, tout: int) -> float:
    for key, (pin, pout) in PRICING.items():
        if model.startswith(key):
            return (tin * pin + tout * pout) / 1_000_000
    return 0.0


@dataclass
class Response:
    content: list[dict]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    cached: bool = False
    stop_reason: str = "end_turn"

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    @property
    def tool_uses(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class LLM(Protocol):
    def chat(self, role: str, system: str, messages: list[dict], tools: list[dict] | None = None,
             max_tokens: int = 1500) -> Response: ...


class AnthropicLLM:
    def __init__(self, settings: Settings, base_url: str = "https://api.anthropic.com", post: Callable | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.s, self.base_url, self._post, self._sleep = settings, base_url, post or httpx.post, sleep
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._cassette = Path(settings.cassette) if settings.cassette else None
        if self._cassette and self._cassette.is_file():
            for line in self._cassette.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    e = json.loads(line)
                    self._cache[e["key"]] = e

    def model_for(self, role: str) -> str:
        return {"research": self.s.research_model, "draft": self.s.draft_model}.get(role, self.s.fast_model)

    def chat(self, role, system, messages, tools=None, max_tokens=1500) -> Response:
        model = self.model_for(role)
        key = hashlib.sha256(json.dumps([model, system, messages, tools], sort_keys=True, default=str).encode()).hexdigest()
        hit = self._cache.get(key)
        if hit and self.s.llm_mode != "live":
            return Response(hit["content"], model, hit["input_tokens"], hit["output_tokens"], 0.0, 0.0, True, hit.get("stop_reason", "end_turn"))
        if self.s.llm_mode == "replay":
            raise LLMError("no recorded model response for this request (replay mode)")
        if not self.s.anthropic_key:
            raise LLMNotConfigured("ANTHROPIC_API_KEY is not set")
        if self.s.max_cost_per_lead_usd and not any(model.startswith(k) for k in PRICING):
            raise LLMError(f"no price is known for {model}, so the cost ceiling cannot be enforced; add it to PRICING in app/llm.py")
        # No temperature: current models reject sampling parameters.
        payload: dict = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        if tools:
            payload["tools"] = tools
        t0 = time.perf_counter()
        resp = self._send(payload)
        body = resp.json()
        usage = body.get("usage", {})
        tin, tout = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
        out = Response(body.get("content", []), model, tin, tout, (time.perf_counter() - t0) * 1000,
                       cost_of(model, tin, tout), False, body.get("stop_reason", "end_turn"))
        if out.stop_reason == "max_tokens":
            raise LLMError("the model reply was cut off at the token limit")
        if out.stop_reason == "refusal":
            raise LLMError("the model declined this request")
        if self._cassette:
            rec = {"key": key, "content": out.content, "input_tokens": tin, "output_tokens": tout, "stop_reason": out.stop_reason}
            with self._lock:
                self._cache[key] = rec
                self._cassette.parent.mkdir(parents=True, exist_ok=True)
                with self._cassette.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
        return out

    def _send(self, payload: dict) -> httpx.Response:
        """POST with a few retries for rate limits, overload and network trouble."""
        headers = {"x-api-key": self.s.anthropic_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        for attempt in range(1, ATTEMPTS + 1):
            resp, problem = None, ""
            try:
                resp = self._post(f"{self.base_url}/v1/messages", headers=headers, json=payload, timeout=90)
            except httpx.TransportError as exc:
                problem = f"the Anthropic API could not be reached ({exc.__class__.__name__})"
            if resp is not None:
                if resp.status_code < 400:
                    return resp
                problem = {401: "the Anthropic API rejected the key (401)", 429: "the Anthropic API is rate limiting requests (429)"}.get(
                    resp.status_code, f"the Anthropic API returned {resp.status_code}: {resp.text[:160]}")
                if resp.status_code not in RETRY_STATUS:
                    raise LLMError(problem)
            if attempt < ATTEMPTS:
                asked = resp.headers.get("retry-after", "") if resp is not None else ""
                self._sleep(min(float(asked), 20.0) if asked.replace(".", "", 1).isdigit() else 2.0 ** attempt)
        raise LLMError(problem)


@dataclass
class ScriptedLLM:
    """Test double: ``handler(role, system, messages, tools) -> list[dict] | str`` returns content blocks (or plain text)."""
    handler: Callable[..., list[dict] | str]
    calls: list[dict] = field(default_factory=list)

    def chat(self, role, system, messages, tools=None, max_tokens=1500) -> Response:
        self.calls.append({"role": role, "system": system, "messages": json.loads(json.dumps(messages, default=str)), "tools": tools})
        out = self.handler(role, system, messages, tools)
        content = [{"type": "text", "text": out}] if isinstance(out, str) else out
        tokens = len(json.dumps(messages, default=str)) // 4
        return Response(content, f"scripted-{role}", tokens, len(json.dumps(content)) // 4, 1.0, 0.0,
                        stop_reason="tool_use" if any(b.get("type") == "tool_use" for b in content) else "end_turn")


class Meter:
    """Accumulates usage for one lead and enforces the per-lead cost ceiling."""

    def __init__(self, max_cost_usd: float = 0.0):
        self.max_cost = max_cost_usd
        self.cost = 0.0
        self.input_tokens = 0
        self.output_tokens = 0
        self.calls = 0
        self.llm_ms = 0.0

    def add(self, r: Response) -> None:
        self.cost += r.cost_usd
        self.input_tokens += r.input_tokens
        self.output_tokens += r.output_tokens
        self.calls += 1
        self.llm_ms += r.latency_ms


class MeteredLLM:
    def __init__(self, llm: LLM, meter: Meter):
        self.llm, self.meter = llm, meter

    def chat(self, role, system, messages, tools=None, max_tokens=1500) -> Response:
        if self.meter.max_cost and self.meter.cost >= self.meter.max_cost:
            raise BudgetExceeded(f"per-lead cost ceiling of ${self.meter.max_cost:.2f} reached")
        r = self.llm.chat(role, system, messages, tools, max_tokens)
        self.meter.add(r)
        return r


def parse_json_object(text: str) -> dict:
    """First JSON object in a model reply (tolerates code fences or prose around it)."""
    start = text.find("{")
    if start < 0:
        raise LLMError(f"the model reply contained no JSON object: {text[:100]!r}")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError as exc:
                    raise LLMError(f"the model reply was not valid JSON: {exc.msg}") from exc
    raise LLMError("the model reply had an unterminated JSON object")
