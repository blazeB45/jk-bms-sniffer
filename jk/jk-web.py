#!/usr/bin/env python3
"""Server web: pagini statice din ~/www + /api/history din SQLite."""
import http.server, json, os, sqlite3, time, urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
WWW = os.path.join(os.path.dirname(BASE), "www")
DB = os.path.join(BASE, "history.db")


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=WWW, **k)

    def log_message(self, *args):
        pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path != "/api/history":
            return super().do_GET()
        q = urllib.parse.parse_qs(u.query)
        try:
            hours = min(max(float(q.get("hours", ["24"])[0]), 0.1), 8760)
        except ValueError:
            hours = 24
        bucket = max(30, int(hours * 3600 / 700))      # ~700 puncte pe grafic
        since = int(time.time() - hours * 3600)
        try:
            con = sqlite3.connect("file:" + DB + "?mode=ro", uri=True, timeout=10)
            rows = con.execute(
                "SELECT (ts/?)*?, AVG(v), AVG(i), AVG(p), AVG(soc), AVG(cap), AVG(t1), "
                "AVG(t2), AVG(tm), MIN(cmin), MAX(cmax), MAX(delta) "
                "FROM samples WHERE ts >= ? GROUP BY ts/? ORDER BY 1",
                (bucket, bucket, since, bucket)).fetchall()
            con.close()
            body = json.dumps({"bucket": bucket, "rows": rows}).encode()
            code = 200
        except Exception as e:
            body = json.dumps({"error": str(e), "rows": []}).encode()
            code = 500
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
