"""Serve the cited, immutable course snippets on loopback. No upstream requests."""

import json
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# Use only public prompt and snippet files; grading keys are never served.
def read_rows(folder, name):
    return [
        json.loads(row)
        for row in (folder / name).read_text(encoding="utf-8").splitlines()
        if row
    ]


def main():
    folders = [ROOT / "eval", ROOT / "eval" / "holdout-v2", ROOT / "eval" / "holdout-v3", ROOT / "eval" / "holdout-v4"]
    documents = {}
    cases = []
    for folder in folders:
        if not folder.is_dir():
            continue
        cases.extend(read_rows(folder, "cases.jsonl"))
        for row in read_rows(folder, "corpus.jsonl"):
            if row["id"] in documents:
                raise ValueError("Duplicate document ID across public corpora")
            documents[row["id"]] = row

    class SourceHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                title = "第十四题 · 固定资料索引"
                groups = []
                for case in cases:
                    links = "".join(
                        f'<li><a href="/sources/{escape(id)}">{escape(id)}　{escape(doc["title"])}</a></li>'
                        for id, doc in documents.items()
                        if doc["case_id"] == case["id"]
                    )
                    groups.append(
                        f"<h2>{escape(case['id'])}</h2><p>{escape(case['question'])}</p><ul>{links}</ul>"
                    )
                content = "".join(groups)
            elif self.path.startswith("/sources/") and self.path[9:] in documents:
                doc = documents[self.path[9:]]
                title = doc["title"]
                content = f'<p>{escape(doc["text"])}</p><p><small>固定评测材料 · {escape(doc["id"])}</small></p><p><a href="/">全部题目与资料</a></p>'
            else:
                return self.send_error(404)
            body = (
                f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>'
                f"<style>body{{max-width:46rem;margin:3rem auto;padding:0 1.3rem;font:18px/1.75 system-ui,sans-serif;color:#172538}}h1{{font-size:1.7rem}}a{{color:#125878}}</style>"
                f"<main><h1>{escape(title)}</h1>{content}</main></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 8765), SourceHandler)
    print("固定资料索引位于 http://127.0.0.1:8765/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
