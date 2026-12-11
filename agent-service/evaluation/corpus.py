"""Validated frozen documents and deterministic lexical retrieval."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit


def lines(path):
    with Path(path).open(encoding="utf-8") as handle:
        for i, text in enumerate(handle, 1):
            if text.strip():
                try:
                    yield json.loads(text)
                except ValueError as exc:
                    raise ValueError(f"{path}:{i}: invalid JSON") from exc


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_data(root):
    cases = list(lines(root / "cases.jsonl"))
    rows = defaultdict(list)
    ids = set()
    for c in cases:
        if (
            not all(
                isinstance(c.get(k), str) and c[k].strip()
                for k in ("id", "question", "category")
            )
            or c["id"] in ids
        ):
            raise ValueError("Invalid or duplicate case")
        ids.add(c["id"])
    if not ids:
        raise ValueError("Empty case set")
    keys, urls = set(), set()
    for d in lines(root / "corpus.jsonl"):
        if not all(
            isinstance(d.get(k), str) and d[k].strip()
            for k in ("case_id", "id", "url", "text", "title")
        ):
            raise ValueError("Invalid document")
        pair, url_key = (d["case_id"], d["id"]), (d["case_id"], d["url"])
        u = urlsplit(d["url"])
        if (
            pair in keys
            or url_key in urls
            or u.scheme not in ("http", "https")
            or not u.netloc
            or re.search(r"[\s<>]", d["url"])
        ):
            raise ValueError(f"Invalid or duplicate document {pair}")
        if d["case_id"] not in ids or len(d["text"]) > 900:
            raise ValueError(
                f"Unknown case or text exceeds shared 900-character limit: {pair}"
            )
        keys.add(pair)
        urls.add(url_key)
        rows[d["case_id"]].append(d)
    if set(rows) != ids:
        raise ValueError("Missing documents for one or more cases")
    return cases, rows


def terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    charseq = re.findall(r"[\u3400-\u9fff]+", text)
    return (
        set(re.findall(r"[a-z0-9]+", text))
        | {s[i : i + 2] for s in charseq for i in range(len(s) - 1)}
        | {c for s in charseq for c in s}
    )


class FrozenSearch:
    """Each arm gets its own search history and global query budget."""

    def __init__(self, docs, budget=3):
        self.docs = docs
        self.budget = budget
        self.history = []
        self.denied = 0

    async def __call__(self, query):
        if len(self.history) >= self.budget:
            self.denied += 1
            raise ValueError("Shared search budget exhausted")
        q = terms(query)

        def score(doc):
            title, body = terms(doc["title"]), terms(doc["text"])
            return sum(
                (3 if len(t) > 1 else 1)
                * ((2 if t in title else 0) + (1 if t in body else 0))
                for t in q
            )

        ranked = sorted(
            ((score(d), d) for d in self.docs),
            key=lambda item: (-item[0], item[1]["id"]),
        )
        hits = [d for s, d in ranked if s > 0][:3]
        self.history.append({"query": query, "hits": [d["id"] for d in hits]})
        return {
            "query": query,
            "count": len(hits),
            "results": [
                {"title": d["title"], "url": d["url"], "content": d["text"]}
                for d in hits
            ],
            "cache_status": "frozen",
        }
