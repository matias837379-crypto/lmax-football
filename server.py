from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import urllib.request, json, os, sys, ssl, time
from pathlib import Path
from collections import OrderedDict

os.chdir(Path(__file__).resolve().parent)

ctx = ssl.create_default_context()

# Caché de probe: URL -> (ok: bool, timestamp)
PROBE_CACHE = OrderedDict()
PROBE_TTL = 45  # segundos
PROBE_CACHE_MAX = 400

def cache_get(u):
    item = PROBE_CACHE.get(u)
    if not item:
        return None
    ok, ts = item
    if time.time() - ts > PROBE_TTL:
        PROBE_CACHE.pop(u, None)
        return None
    return ok

def cache_set(u, ok):
    PROBE_CACHE[u] = (ok, time.time())
    while len(PROBE_CACHE) > PROBE_CACHE_MAX:
        PROBE_CACHE.popitem(last=False)

def is_real_hls(data: bytes) -> bool:
    """Distingue master (#EXT-X-STREAM-INF) y media (#EXT-X-TARGETDURATION) de basura."""
    if not data.startswith(b"#EXTM3U") and b"#EXTM3U" not in data[:32]:
        return False
    # Cualquiera de estos tags indica playlist HLS real
    return (b"#EXT-X-TARGETDURATION" in data or
            b"#EXT-X-STREAM-INF" in data or
            b"#EXTINF:" in data or
            b"#EXT-X-MEDIA-SEQUENCE" in data)

def probe(u: str) -> bool:
    """
    Probe robusto:
    - Caché 45s
    - HEAD primero
    - GET con Range + validación de Content-Range / 206
    - Detección master vs media vs HTML de error
    """
    cached = cache_get(u)
    if cached is not None:
        return cached

    try:
        parsed = urlparse(u)
        if parsed.scheme not in ("http", "https"):
            cache_set(u, False)
            return False

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "close",
        }

        # HEAD barato
        try:
            req = urllib.request.Request(u, method="HEAD", headers=headers)
            with urllib.request.urlopen(req, timeout=5, context=ctx) as r:
                if r.status not in (200, 206, 301, 302, 303, 307, 308):
                    cache_set(u, False)
                    return False
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    cache_set(u, False)
                    return False
                if "mpegurl" in ctype or "application/vnd.apple.mpegurl" in ctype:
                    cache_set(u, True)
                    return True
        except Exception:
            pass

        # GET con Range
        headers["Range"] = "bytes=0-4095"
        req = urllib.request.Request(u, headers=headers)
        with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
            status = r.status
            if status not in (200, 206):
                cache_set(u, False)
                return False

            # Red flag: pidió Range y recibió 200 + HTML
            ctype = (r.headers.get("Content-Type") or "").lower()
            content_range = r.headers.get("Content-Range") or ""
            head = r.read(4096).lstrip()

            if not head:
                cache_set(u, False)
                return False

            lower = head[:300].lower()
            if (lower.startswith(b"<!doc") or lower.startswith(b"<html") or
                b"<title>403" in lower or b"<title>404" in lower or
                b"access denied" in lower or b"forbidden" in lower):
                cache_set(u, False)
                return False

            # Si es 200 y no trae Content-Range cuando pedimos Range, sospechoso si es HTML-ish
            if status == 200 and not content_range and "text/html" in ctype:
                cache_set(u, False)
                return False

            # Playlist HLS real
            if (u.split("?")[0].lower().endswith((".m3u8", ".m3u")) or
                "mpegurl" in ctype or "application/vnd.apple.mpegurl" in ctype):
                ok = is_real_hls(head)
                cache_set(u, ok)
                return ok

            # Otros streams (ts, mp4, etc.)
            cache_set(u, True)
            return True

    except Exception:
        cache_set(u, False)
        return False

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path == "/health":
            body = b"{\"status\":\"ok\"}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/check?"):
            u = parse_qs(urlparse(self.path).query).get("u", [""])[0]
            ok = probe(u) if u else False
            body = json.dumps({"ok": ok}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            super().do_GET()

PORT = int(os.environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else 8000))
server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
print("LMAX FOOTBALL V20.1 activo en http://127.0.0.1:%d  (Ctrl+C para cerrar)" % PORT, flush=True)
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    server.server_close()
