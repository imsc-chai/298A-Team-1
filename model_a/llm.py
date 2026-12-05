"""Small wrapper around the local model (Ollama). Supports JSON-schema constrained output and usage tracking."""

import json
import urllib.request

OLLAMA_CHAT = "http://localhost:11434/api/chat"


class LLM:
    def __init__(self, model="qwen3.5:9b", num_ctx=16384, think=False):
        self.model, self.num_ctx, self.think = model, num_ctx, think
        self.usage = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}

    def chat(self, system, user, schema=None, images=None):
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if images:
            msgs[-1]["images"] = images
        payload = {"model": self.model, "messages": msgs, "stream": False, "think": self.think,
                   "options": {"temperature": 0, "num_ctx": self.num_ctx}}
        if schema:
            payload["format"] = schema
        req = urllib.request.Request(OLLAMA_CHAT, json.dumps(payload).encode(), {"Content-Type": "application/json"})
        r = json.loads(urllib.request.urlopen(req, timeout=900).read())
        self.usage["llm_calls"] += 1
        self.usage["tokens_in"] += r.get("prompt_eval_count", 0)
        self.usage["tokens_out"] += r.get("eval_count", 0)
        text = r["message"]["content"].strip()
        if schema:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                start, end = text.find("{"), text.rfind("}")
                return json.loads(text[start:end + 1]) if start >= 0 else {}
        return text
