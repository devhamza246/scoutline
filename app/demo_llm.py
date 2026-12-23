"""A rule-based stand-in for the language model, used by the offline sandbox (demo mode) and in CI.

It implements the same tool-using interface as the real model, so the entire pipeline (fetching, fact verification, drafting,
checking, queueing, approval, dry-run sending) runs end to end with no API key and no network. It is NOT a language model:
its drafts are templates. Approval-rate and writing-quality numbers can only come from the real model.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .llm import Response

NEWS_VERBS = r"(?:launched|opened|hired|raised|expanded|partnered|published|won|announced)"


def _blocks(content: Any) -> list[dict]:
    return content if isinstance(content, list) else [{"type": "text", "text": str(content)}]


def _observed(messages: list[dict]) -> dict:
    """Reconstruct what the research session has done so far from the conversation."""
    fetched: dict[str, str] = {}   # url -> text
    news: list[dict] = []
    calls: list[tuple[str, dict]] = []
    recorded = 0
    for m in messages:
        for b in _blocks(m["content"]):
            if b.get("type") == "tool_use":
                calls.append((b["name"], b.get("input") or {}))
            elif b.get("type") == "tool_result":
                text = b.get("content", "")
                try:
                    data = json.loads(text) if isinstance(text, str) else text
                except (TypeError, ValueError):
                    data = None
                if isinstance(data, dict) and "text" in data:
                    fetched[data["url"]] = data["text"]
                elif isinstance(data, list):
                    news.extend(x for x in data if isinstance(x, dict) and "snippet" in x)
                elif isinstance(text, str) and text.startswith("Recorded"):
                    recorded += 1
    return {"fetched": fetched, "news": news, "calls": calls, "recorded": recorded}


def _tool(name: str, args: dict, n: int) -> dict:
    return {"type": "tool_use", "id": f"toolu_demo_{name}_{n}", "name": name, "input": args}


def _research_step(messages: list[dict]) -> list[dict]:
    first = _blocks(messages[0]["content"])[0]["text"]
    domain = re.search(r"website: https://([^/\s)]+)/", first).group(1)
    company = re.search(r"Company: (.+?) \(website", first).group(1)
    obs = _observed(messages)
    done_fetch = {c[1].get("url") for c in obs["calls"] if c[0] == "fetch_page"}
    n = len(obs["calls"])
    for path in ("/", "/about", "/news"):
        url = f"https://{domain}{path}"
        if url not in done_fetch:
            return [{"type": "text", "text": f"Fetching {path or 'home'}."}, _tool("fetch_page", {"url": url}, n)]
    if not any(c[0] == "search_news" for c in obs["calls"]):
        return [_tool("search_news", {"query": company}, n)]
    if any(c[0] == "record_fact" for c in obs["calls"]):
        return [{"type": "text", "text": "done"}]
    # pick facts: recent news first, then customers, then founding
    sources: list[tuple[str, str]] = [(u, t) for u, t in obs["fetched"].items()]
    sources += [(i["url"], f"{i['title']} - {i['source']} ({i['date']}). {i['snippet']}") for i in obs["news"]]
    picks: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(url: str, sentence: str) -> None:
        key = sentence.lower()
        if key not in seen and len(picks) < 4:
            seen.add(key)
            picks.append((url, sentence))

    name_re = re.escape(company)
    for url, text in sources:                                   # 1) recent news sentences
        for m in re.finditer(rf"{name_re} {NEWS_VERBS} [^.]*\.", text):
            add(url, m.group(0).strip())
    if len(picks) < 3:
        for url, text in sources:                               # 2) customers / scale sentence
            for m in re.finditer(rf"[^.]*(?:{name_re})[^.]*\.", text):
                s = m.group(0).strip()
                if re.search(r"\bmore than\b|\bhas \w+ .*customers|\bschedules\b|\binstalled\b|\bsupplies\b|\binsures\b|\bhosts\b", s):
                    add(url, s)
    if len(picks) < 3:
        for url, text in sources:                               # 3) founded / HQ
            m = re.search(rf"{name_re} was founded in \d{{4}} and is headquartered in [A-Z][A-Za-z ]+\.", text)
            if m:
                add(url, m.group(0).strip())
    out: list[dict] = [{"type": "text", "text": "Recording facts."}]
    for i, (url, sentence) in enumerate(picks):
        out.append(_tool("record_fact", {"statement": sentence, "source_url": url, "quote": sentence}, n + i))
    return out


def _draft(prompt: str) -> str:
    first = re.search(r"First name: (.*)", prompt).group(1).strip()
    company = re.search(r"Company: (.*)", prompt).group(1).strip()
    facts = json.loads(re.search(r"<facts>\n(.*?)\n</facts>", prompt, re.S).group(1))
    offer = re.search(r"<offer>\n(.*?)\n</offer>", prompt, re.S).group(1).strip()
    sender = re.search(r"Sender name: (.*)", prompt).group(1).strip() or "The team"
    offer_clause = offer[0].lower() + offer[1:] if offer else "we help teams like yours"
    offer_clause = offer_clause.rstrip(".")
    lines, claims = [], []
    s1 = f"I saw that {facts[0]['statement'].rstrip('.')}." if facts else ""
    if s1:
        lines.append(s1)
        claims.append({"sentence": s1, "fact_ids": [facts[0]["id"]]})
    if len(facts) > 1:
        s2 = f"I also noticed that {facts[1]['statement'].rstrip('.')}."
        lines.append(s2)
        claims.append({"sentence": s2, "fact_ids": [facts[1]["id"]]})
    lines.append(f"I'm reaching out because {offer_clause}.")
    lines.append("Would a short call next week be useful?")
    body = f"Hi {first},\n\n" + " ".join(lines[:-1]) + "\n\n" + lines[-1] + f"\n\nBest,\n{sender}"
    return json.dumps({"subject": f"Quick question for {company}", "body": body, "claims": claims})


def _verify(prompt: str) -> str:
    """Word overlap: supported if nearly every longer word of the statement occurs in the evidence."""
    items = json.loads(prompt.split("<items>\n", 1)[1].rsplit("\n</items>", 1)[0])
    verdicts = []
    for it in items:
        words = {w for w in re.findall(r"[a-z0-9]+", it["statement"].lower()) if len(w) > 3} - {"that", "also", "noticed"}
        known = set(re.findall(r"[a-z0-9]+", it["evidence"].lower()))
        verdicts.append({"id": it["id"], "supported": len(words & known) >= 0.8 * len(words)})
    return json.dumps({"verdicts": verdicts})


class DemoLLM:
    def chat(self, role: str, system: str, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 1500) -> Response:
        if role == "research":
            content = _research_step(messages)
        elif role == "draft":
            content = [{"type": "text", "text": _draft(_blocks(messages[0]["content"])[0]["text"])}]
        elif role == "verify":
            content = [{"type": "text", "text": _verify(_blocks(messages[0]["content"])[0]["text"])}]
        else:
            content = [{"type": "text", "text": "{}"}]
        tokens = len(json.dumps(messages, default=str)) // 4
        return Response(content, "demo-rules", tokens, len(json.dumps(content)) // 4, 0.0, 0.0,
                        stop_reason="tool_use" if any(b.get("type") == "tool_use" for b in content) else "end_turn")
