"""Small JSON API plus a single-page UI, using only the standard library.

Start with:  python -m matcher.cli serve   then open http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import re
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .data import load_dataset
from .parse import parse_text
from .requirement import ValidationError
from .service import MatchingService
from .store import HoldConflict, NotFound, Store

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 64 * 1024


def make_handler(service: MatchingService, quiet: bool = False):
    class Handler(BaseHTTPRequestHandler):
        server_version = "VeridiaMatcher/1.0"

        def log_message(self, fmt, *args):
            if not quiet:
                sys.stderr.write("%s %s\n" % (self.command, fmt % args))

        # ---- helpers ----------------------------------------------------
        def _send(self, status: int, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, indent=2).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError:
                raise ValidationError([{"field": "Content-Length", "message": "must be a non-negative integer"}])
            if length < 0:
                raise ValidationError([{"field": "Content-Length", "message": "must be a non-negative integer"}])
            if length > MAX_BODY:
                raise ValidationError([{"field": "body", "message": "request too large"}])
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                raise ValidationError([{"field": "body", "message": "not valid JSON"}])
            if not isinstance(data, dict):
                raise ValidationError([{"field": "body", "message": "must be a JSON object"}])
            return data

        def _dispatch(self, method: str):
            url = urlparse(self.path)
            path = url.path.rstrip("/") or "/"
            query = parse_qs(url.query)
            try:
                if method == "GET" and path == "/":
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
                if method == "GET" and path == "/api/health":
                    ds = service.dataset
                    return self._send(200, {"ok": True, "dataset_version": ds.version,
                                            "suppliers": len(ds.suppliers)})
                if method == "GET" and path == "/api/data-issues":
                    return self._send(200, [i.__dict__ for i in service.dataset.issues])
                if method == "POST" and path == "/api/parse":
                    text = self._body().get("text", "")
                    if text is not None and not isinstance(text, str):
                        raise ValidationError([{"field": "text", "message": "must be a string"}])
                    return self._send(200, parse_text(text or ""))
                if method == "POST" and path == "/api/match":
                    return self._send(200, service.match(self._body()))
                if method == "POST" and path == "/api/allocate":
                    return self._send(200, service.allocate(self._body().get("buyers")))
                if method == "GET" and path == "/api/requests":
                    return self._send(200, {"requests": service.store.open_requests()})
                if method == "POST" and path == "/api/requests":
                    return self._send(201, service.create_request(self._body()))

                m = re.fullmatch(r"/api/requests/(REQ-[0-9A-F]{8})(/holds|/close)?", path)
                if m:
                    rid, tail = m.group(1), m.group(2)
                    if method == "GET" and not tail:
                        rev_raw = query.get("revision", [None])[0]
                        rev = None
                        if rev_raw is not None:
                            if not rev_raw.isdigit() or int(rev_raw) < 1:
                                raise ValidationError([{"field": "revision",
                                                        "message": "must be a positive integer"}])
                            rev = int(rev_raw)
                        return self._send(200, service.get_request(rid, rev))
                    if method == "PUT" and not tail:
                        return self._send(200, service.revise_request(rid, self._body()))
                    if method == "POST" and tail == "/holds":
                        uid = str(self._body().get("supplier_uid", "")).strip()
                        return self._send(201, service.hold(rid, uid))
                    if method == "POST" and tail == "/close":
                        service.store.close_request(rid)
                        return self._send(200, {"closed": rid})
                m = re.fullmatch(r"/api/holds/(\d+)", path)
                if m and method == "DELETE":
                    hold = service.store.release_hold(int(m.group(1)))
                    return self._send(200, {"released": hold["id"], "hold": hold})
                return self._send(404, {"error": f"no route for {method} {path}"})
            except ValidationError as e:
                return self._send(400, {"error": "invalid request", "errors": e.errors})
            except NotFound as e:
                return self._send(404, {"error": f"not found: {e}"})
            except HoldConflict as e:
                return self._send(409, {"error": str(e), "held_by_others": e.held,
                                        "capacity": e.capacity})
            except (ValueError, KeyError) as e:
                return self._send(422, {"error": str(e).strip("'\"")})
            except Exception:
                traceback.print_exc()
                return self._send(500, {"error": "internal error"})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return Handler


def serve(host: str, port: int, csv_path: str, db_path: str | None = None):
    service = MatchingService(load_dataset(csv_path), Store(db_path) if db_path else Store())
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"Veridia matcher on http://{host}:{port}  "
          f"({len(service.dataset.suppliers)} suppliers, dataset {service.dataset.version})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
