"""Gemeinsame Test-Hilfen (ab 1.21): Agent-Server auf einem freien Port, von test_agent.py und test_layouts.py benutzt."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import nzblab_agent as a


class Server115:
    """Agent-Server auf einem freien Port für die Tests von 1.15.0."""

    def __init__(self, store=None, **kw):
        self.store = store or a.Store(":memory:")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_handler(self.store, lambda: {}, "geheim", **kw))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_port

    def get(self, path, tok="geheim", headers=None):
        h = dict(headers or {})
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read()), r.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
