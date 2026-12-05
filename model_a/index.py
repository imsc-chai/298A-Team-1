"""Model A, part 2: the retrieval index (on-device).

Every visible item becomes a document: emails, calendar events, file chunks, contacts, and PHOTOS
(transcribed once by the local vision model, so a receipt total or a flyer time becomes searchable).

Search is hybrid:
  - BM25 keyword scoring      (exact names, numbers, rare words)
  - dense embeddings          (nomic-embed-text via Ollama: similar meaning, different words)
  - combined with reciprocal-rank fusion, then optional filters (type, date window)

Everything is cached under cache/model_a/ by content hash, so each document is embedded / each photo
transcribed only once, no matter how many tasks reuse it. All of it runs locally (Ollama on localhost).
"""

import base64
import hashlib
import json
import math
import re
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np

OLLAMA = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
CACHE = Path(__file__).resolve().parents[1] / "cache" / "model_a"
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
TOKEN = re.compile(r"[a-z0-9]+(?:[-'.:/][a-z0-9]+)*")
STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "at", "is", "it", "my", "me", "i", "you",
        "your", "with", "be", "this", "that", "from", "by", "we", "our", "are", "was", "will", "can", "if", "so"}


def _post(path, payload, timeout=900):
    req = urllib.request.Request(OLLAMA + path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def toks(text):
    out = []
    for w in TOKEN.findall((text or "").lower()):
        out.append(w)
        if re.search(r"[-./]", w) and not re.fullmatch(r"[\d.:/-]+", w):  # "photos/event_flyer.png": also its parts
            out += [p for p in re.split(r"[-./_]", w) if p and p != w]
    return [w for w in out if w not in STOP]


def _h(s):
    return hashlib.sha1(s.encode()).hexdigest()


class _JsonCache:
    def __init__(self, name):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.path = CACHE / f"{name}.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.dirty = False

    def get(self, k):
        return self.data.get(k)

    def put(self, k, v):
        self.data[k] = v
        self.dirty = True

    def save(self):
        if self.dirty:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            tmp.replace(self.path)
            self.dirty = False


_EMB = None
_CAP = None


def _emb_cache():
    global _EMB
    if _EMB is None:
        _EMB = _JsonCache("embeddings")
    return _EMB


def _cap_cache():
    global _CAP
    if _CAP is None:
        _CAP = _JsonCache("photo_transcripts")
    return _CAP


def embed(texts, prefix):
    """Embeddings for texts (cached). prefix: 'search_document' or 'search_query' (nomic convention)."""
    cache, out, todo = _emb_cache(), [None] * len(texts), []
    for i, tx in enumerate(texts):
        v = cache.get(_h(prefix + tx))
        if v is None:
            todo.append(i)
        else:
            out[i] = v
    for start in range(0, len(todo), 32):
        batch = todo[start:start + 32]
        r = _post("/api/embed", {"model": EMBED_MODEL, "input": [f"{prefix}: {texts[i][:2000]}" for i in batch]})
        for i, v in zip(batch, r["embeddings"]):
            v = [round(x, 5) for x in v]
            cache.put(_h(prefix + texts[i]), v)
            out[i] = v
    cache.save()
    return np.array(out, dtype=np.float32)


def transcribe_photo(abs_path, vision_model="qwen3.5:9b"):
    """Exact text of a photo (receipt, flyer), made once by the local vision model and cached by image hash."""
    raw = Path(abs_path).read_bytes()
    key = hashlib.sha1(raw).hexdigest()
    cache = _cap_cache()
    if cache.get(key):
        return cache.get(key)
    r = _post("/api/chat", {"model": vision_model, "stream": False, "think": False, "options": {"temperature": 0},
                            "messages": [{"role": "user", "images": [base64.b64encode(raw).decode()],
                                          "content": "Transcribe ALL text in this image exactly, line by line, "
                                                     "keeping every number, date and time. Then add one line "
                                                     "starting 'SUMMARY:' saying what the image is."}]})
    text = r["message"]["content"].strip()
    cache.put(key, text)
    cache.save()
    return text


def _when(iso):
    d = datetime.strptime(iso, "%Y-%m-%dT%H:%M")
    return f"{WD[d.weekday()]} {d.strftime('%b')} {d.day} {d.strftime('%H:%M')}"


def build_documents(sync):
    """Turn a sync() snapshot into searchable documents: {id, ref, kind, time, text}."""
    docs = []
    names = {c["id"]: c["name"] for c in sync["contacts"]}
    for e in sync["events"]:
        who = ", ".join(e.get("attendees") or [])
        docs.append({"ref": e["id"], "kind": "event", "time": e["start"], "status": e.get("status"),
                     "text": f"CALENDAR EVENT {e['id']}: {e['title']} | {_when(e['start'])} to {e['end'][11:]} | "
                             f"location: {e.get('location') or '-'} | with: {who or '-'} | status: {e.get('status')}"
                             + (f" | notes: {e['notes']}" if e.get("notes") else "")})
    for m in sync["emails"]:
        to = ", ".join(t["name"] for t in m["to"])
        docs.append({"ref": m["id"], "kind": "email", "time": m["timestamp"],
                     "text": f"EMAIL {m['id']} ({m['folder']}) | {_when(m['timestamp'])} | from: {m['from']['name']} "
                             f"<{m['from']['address']}> | to: {to} | subject: {m['subject']}\n{m['body'][:1500]}"})
    for f in sync["files"]:
        if f["media_type"] == "image/png":
            docs.append({"ref": f["path"], "kind": "photo", "time": f["created_at"],
                         "text": f"PHOTO {f['path']} (taken {_when(f['created_at'])}):\n{transcribe_photo(f['abs_path'])}"})
            continue
        lines, chunk, n = f["content"].split("\n"), [], 0
        for ln in lines + [None]:
            if ln is not None and sum(len(x) for x in chunk) + len(ln) < 900:
                chunk.append(ln)
                continue
            if chunk and "".join(chunk).strip():
                header = lines[0] if n and f["media_type"] == "text/csv" else ""  # keep CSV header on every chunk
                docs.append({"ref": f["path"], "kind": "file", "time": f["modified_at"],
                             "text": f"FILE {f['path']} (part {n + 1}, modified {_when(f['modified_at'])}):\n"
                                     + (header + "\n" if header else "") + "\n".join(chunk)})
                n += 1
            chunk = [ln] if ln is not None else []
    for c in sync["contacts"]:
        docs.append({"ref": c["id"], "kind": "contact", "time": None,
                     "text": f"CONTACT {c['id']}: {c['name']} | {c['relation']} | {c['email']}"})
    del names
    return docs


class Index:
    def __init__(self, docs):
        self.docs = docs
        self.tok = [toks(d["text"]) for d in docs]
        self.df = Counter(w for t in self.tok for w in set(t))
        self.avg = sum(len(t) for t in self.tok) / max(len(self.tok), 1)
        self.vec = embed([d["text"] for d in docs], "search_document")
        self.vec /= np.linalg.norm(self.vec, axis=1, keepdims=True) + 1e-9

    def _bm25(self, q, k1=1.4, b=0.75):
        n = len(self.docs)
        scores = np.zeros(n)
        for w in set(toks(q)):
            if w not in self.df:
                continue
            idf = math.log(1 + (n - self.df[w] + 0.5) / (self.df[w] + 0.5))
            for i, t in enumerate(self.tok):
                tf = t.count(w)
                if tf:
                    scores[i] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(t) / self.avg))
        return scores

    def search(self, query, k=10, kinds=None, after=None, before=None, mode="hybrid", bm25_weight=0.5):
        """Top-k documents for a query. kinds: e.g. {'email','event'}; after/before: ISO time bounds."""
        allowed = [i for i, d in enumerate(self.docs)
                   if (not kinds or d["kind"] in kinds)
                   and (not after or not d["time"] or d["time"] >= after)
                   and (not before or not d["time"] or d["time"] <= before)]
        if not allowed:
            return []
        rank = {}
        if mode in ("hybrid", "bm25"):
            s = self._bm25(query)
            for r, i in enumerate(sorted(allowed, key=lambda i: -s[i])):
                if s[i] > 0:
                    rank.setdefault(i, 0.0)
                    rank[i] += (bm25_weight if mode == "hybrid" else 1.0) / (60 + r)
        if mode in ("hybrid", "dense"):
            qv = embed([query], "search_query")[0]
            qv /= np.linalg.norm(qv) + 1e-9
            s = self.vec @ qv
            for r, i in enumerate(sorted(allowed, key=lambda i: -s[i])):
                rank.setdefault(i, 0.0)
                rank[i] += 1 / (60 + r)
        best = sorted(rank, key=lambda i: -rank[i])[:k]
        return [dict(self.docs[i], score=round(rank[i], 5)) for i in best]
