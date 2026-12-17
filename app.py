"""SPR teacher page: a tiny web app that shows each teacher their own pending-SPR list.

How it works
- A teacher opens  https://<your-host>/t/<code>   (the 12-character code comes from the
  `link_code` column of the Metabase campaign query, card 5352).
- The app logs in to Metabase with a dedicated account, runs card 5354 with that code
  (Metabase checks the code, so nothing else is exposed) and renders the result.
- Data is live: every page view reads the current Metabase result (cached 5 minutes).

Only the Python standard library is used. No packages to install.

Environment variables (set them in your host's dashboard, never in this file):
  METABASE_URL    e.g. https://metabase.codeyoung.com
  METABASE_USER   login of a dedicated Metabase account that can run card 5354
  METABASE_PASS   its password
  CARD_ID         optional, default 5354
  PORT            optional, default 8000
"""
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

METABASE_URL = os.environ.get("METABASE_URL", "").rstrip("/")
METABASE_USER = os.environ.get("METABASE_USER", "")
METABASE_PASS = os.environ.get("METABASE_PASS", "")
CARD_ID = int(os.environ.get("CARD_ID", "5354"))
LOOKUP_CARD_ID = int(os.environ.get("LOOKUP_CARD_ID", "5368"))
PORT = int(os.environ.get("PORT", "8000"))
CACHE_SECONDS = 300
CODE_RE = re.compile(r"^[0-9a-f]{12}$")

_lock = threading.Lock()
_session = {"id": None}
_cache = {}  # code -> (expires_at, result)


def _request(path, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Metabase-Session"] = token
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(METABASE_URL + path, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def _login():
    out = _request("/api/session", {"username": METABASE_USER, "password": METABASE_PASS})
    _session["id"] = out["id"]


def run_card(code, card_id=None, pid="pc"):
    """Run the Metabase card for one teacher code. Returns (columns, rows)."""
    card_id = card_id or CARD_ID
    params = [{
        "id": pid,
        "type": "string/=",
        "target": ["variable", ["template-tag", "code"]],
        "value": [code],
    }]
    for attempt in range(2):
        with _lock:
            if not _session["id"]:
                _login()
            token = _session["id"]
        try:
            res = _request("/api/card/%d/query" % card_id, {"parameters": params}, token)
            break
        except urllib.error.HTTPError as err:
            if err.code in (401, 403) and attempt == 0:
                with _lock:
                    _session["id"] = None
                continue
            raise
    if res.get("error"):
        raise RuntimeError(str(res["error"])[:200])
    cols = [c["name"] for c in res["data"]["cols"]]
    return cols, res["data"]["rows"]


def get_data(code):
    now = time.time()
    hit = _cache.get(code)
    if hit and hit[0] > now:
        return hit[1]
    result = run_card(code)
    _cache[code] = (now + CACHE_SECONDS, result)
    if len(_cache) > 2000:
        _cache.clear()
    return result


STYLE = """
body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f5f6f8;color:#1c1f23}
.wrap{max-width:760px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:20px;margin:8px 0 4px}p{margin:4px 0 12px;color:#4a5058}
.btns a{display:inline-block;margin:6px 8px 6px 0;padding:10px 14px;border-radius:8px;text-decoration:none;font-weight:600;font-size:14px}
.b1{background:#1a6dff;color:#fff}.b2{background:#fff;color:#1a6dff;border:1px solid #1a6dff}
table{width:100%;border-collapse:collapse;background:#fff;border-radius:8px;overflow:hidden;margin-top:12px}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid #e8eaed;font-size:14px}
th{background:#eef1f5;font-size:12px;text-transform:uppercase;letter-spacing:.03em;color:#5a626b}
.warn{background:#fff4e5;border:1px solid #f5c26b;color:#7a4b00;padding:10px 12px;border-radius:8px;margin:8px 0;font-size:14px}
.tbl a{color:#1a6dff;font-weight:600;text-decoration:none}
.empty{background:#fff;padding:20px;border-radius:8px;margin-top:12px}
.note{font-size:12px;color:#7a828b;margin-top:14px}
"""


def page(body):
    return ("<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Your pending SPRs</title><style>%s</style></head><body><div class='wrap'>%s</div></body></html>"
            % (STYLE, body))


def render(code):
    cols, rows = get_data(code)
    if not rows:
        _c, who = run_card(code, LOOKUP_CARD_ID, "tcode")
        if who:
            name = html.escape(str(who[0][0] or "Teacher"))
            return page("<h1>Hi %s, all your SPRs are sent</h1><p>You have no pending SPRs right now. "
                        "Thank you!</p>" % name)
        return page("<h1>Link not valid</h1><p>Please use the link from your latest message.</p>")
    idx = {c: i for i, c in enumerate(cols)}
    teacher = html.escape(str(rows[0][idx["Teacher"]] or "Teacher"))
    video = rows[0][idx["How To Send SPR (Video)"]]
    form = rows[0][idx["Report Issue (Form)"]]
    show = ["Student (first name)", "Class Completed", "SPR Due For (Class)", "Still With You", "SPR Status"]
    link_i = idx.get("Open SPR (Link)")
    head = "".join("<th>%s</th>" % html.escape(c) for c in show) + ("<th>Update SPR</th>" if link_i is not None else "")

    def _row(r):
        cells = "".join("<td>%s</td>" % html.escape(str(r[idx[c]])) for c in show)
        if link_i is not None:
            u = str(r[link_i] or "")
            cells += ("<td><a href='%s'>Open SPR</a></td>" % html.escape(u, quote=True)
                      if u.startswith("https://epicenter.codeyoung.com/") else "<td></td>")
        return "<tr>%s</tr>" % cells

    body_rows = "".join(_row(r) for r in rows)
    links = ""
    if str(video).startswith("https://"):
        links += "<a class='b1' href='%s'>How to send the SPR (video)</a>" % html.escape(video, quote=True)
    if str(form).startswith("https://"):
        links += "<a class='b2' href='%s'>Report an issue</a>" % html.escape(form, quote=True)
    return page(
        "<h1>Hi %s, %d student SPR(s) not sent yet</h1>"
        "<p><b>Goal:</b> parents receive each child's progress report (SPR) on time after every milestone class.</p>"
        "<p>After classes 6, 12, 20, 30, 40 and 48, open the student's SPR in your dashboard and "
        "click <b>Send SPR</b> within 24 hours.</p>"
        "<div class='warn'>If SPRs are not sent on time, new batches may be paused and students may be moved "
        "to mentors who send SPRs on time.</div>"
        "<p>Can't find a topic, or facing any other issue? Tap <b>Report an issue</b> and describe it in detail "
        "so we can look into it.</p><div class='btns'>%s</div>"
        "<table class='tbl'><tr>%s</tr>%s</table>"
        "<p class='note'>Updated automatically from the latest class data (can be up to a day behind).</p>"
        % (teacher, len(rows), links, head, body_rows))


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, text):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == "/health":
            return self._send(200, "ok")
        m = re.match(r"^/t/([0-9a-f]{12})$", path)
        if not m or not CODE_RE.match(m.group(1)):
            return self._send(404, page("<h1>Link not valid</h1><p>Please use the link from your latest message.</p>"))
        try:
            self._send(200, render(m.group(1)))
        except Exception:
            self._send(503, page("<h1>Temporarily unavailable</h1><p>Please try again in a few minutes.</p>"))

    def log_message(self, fmt, *args):  # keep teacher codes out of the logs
        pass


if __name__ == "__main__":
    if not (METABASE_URL and METABASE_USER and METABASE_PASS):
        raise SystemExit("Set METABASE_URL, METABASE_USER and METABASE_PASS first.")
    print("Serving on port %d" % PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
