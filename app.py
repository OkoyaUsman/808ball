"""
app.py — Flask website for 808ball/score808 fixtures and HLS streaming.

- GET /                     fixture list (from the site's schedule API)
- GET /stream/<id>/<slug>   player page (hls.js), channels from ball808.resolve()
- GET /proxy.m3u8?url=...   fetch upstream playlist w/ required Referer, rewrite
                            all segment/variant/key URIs to local proxy URLs
- GET /proxy.ts?url=...     byte passthrough for .ts/.key segments w/ Referer

All media traffic is same-origin (127.0.0.1) in the browser; the server adds
Referer https://ppdd20.playaindg12.xyz/ on every upstream media request.

Run:  python3 app.py   ->  http://127.0.0.1:8000/
"""

import re
import time
import urllib.error
import urllib.parse
import urllib.request

from flask import Flask, Response, abort, redirect, render_template, request, stream_with_context, url_for

import ball808
from ball808 import DEFAULT_DOMAIN, PLAYER_ORIGIN, UA

app = Flask(__name__)

HOST = "127.0.0.1"
PORT = 8000


@app.template_filter("timefmt")
def timefmt(ts):
    if not ts:
        return "--:--"
    return time.strftime("%H:%M", time.localtime(ts))


@app.template_filter("statefmt")
def statefmt(state):
    return {
        -1: "ended",
        0: "scheduled",
        1: "1st half",
        2: "half time",
        3: "2nd half",
        4: "finished",
        5: "postponed",
        6: "cancelled",
        7: "abandoned",
        8: "interrupted",
    }.get(state, "tbd")

# resolved signed urls per match, so playlist refreshes don't re-sign
_resolve_cache = {}
RESOLVE_TTL = 90  # seconds


def _http_fetch(url, referer=PLAYER_ORIGIN, accept="*/*", extra_headers=None):
    headers = {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": accept,
        "Origin": urllib.parse.urlparse(referer)._replace(path="", params="", query="", fragment="").geturl().rstrip("/") if referer.startswith("http") else "",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers={k: v for k, v in headers.items() if v})
    return urllib.request.urlopen(req, timeout=25)


def _allowed_media(url):
    """Only proxy http(s) URLs; block file://, localhost-internal, etc."""
    try:
        u = urllib.parse.urlparse(url)
    except Exception:
        return False
    if u.scheme not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    if not host:
        return False
    # don't let the proxy be abused to hit local infra
    if host in ("127.0.0.1", "localhost", "::1") or host.startswith("192.168.") \
            or host.startswith("10.") or host.startswith("169.254."):
        return False
    return True


def _proxy_base():
    # build absolute base for rewritten urls (works behind the default host/port)
    return request.host_url.rstrip("/")


def _to_proxy(local_route, target_url):
    return f"{_proxy_base()}/{local_route}?url={urllib.parse.quote(target_url, safe='')}"


def _rewrite_playlist(body_text, playlist_url):
    """Rewrite an m3u8 playlist so every URI goes back through this proxy."""
    base = playlist_url
    out_lines = []
    for raw_line in body_text.splitlines():
        line = raw_line.rstrip("\r")
        stripped = line.strip()

        if not stripped:
            out_lines.append(line)
            continue

        # EXT-X-KEY / EXT-X-MAP carry URI="..."
        if stripped.startswith("#EXT-X-KEY") or stripped.startswith("#EXT-X-MAP"):
            def repl(m):
                uri = m.group(1)
                abs_uri = urllib.parse.urljoin(base, uri)
                return f'URI="{_to_proxy("proxy.ts", abs_uri)}"'
            out_lines.append(URI_RE.sub(repl, line))
            continue

        # any other tag line: pass through untouched
        if stripped.startswith("#"):
            out_lines.append(line)
            continue

        # bare URI line: variant playlist (.m3u8) or segment (.ts/.aac/...)
        abs_uri = urllib.parse.urljoin(base, stripped)
        path = urllib.parse.urlparse(abs_uri).path.lower()
        if path.endswith(".m3u8"):
            out_lines.append(_to_proxy("proxy.m3u8", abs_uri))
        else:
            out_lines.append(_to_proxy("proxy.ts", abs_uri))

    return "\n".join(out_lines) + "\n"


URI_RE = re.compile(r'URI="([^"]+)"')


@app.route("/")
def index():
    domain = request.args.get("d") or DEFAULT_DOMAIN
    try:
        fixtures = ball808.get_fixtures(domain, force=request.args.get("refresh") == "1")
        error = None
    except Exception as e:  # upstream hiccup: show page with error note
        fixtures, error = [], str(e)

    fixtures = [f for f in fixtures if f["state"] != -1]  # -1 = ended; hide finished matches

    leagues = {}
    for f in fixtures:
        leagues.setdefault(f["league"] or "Other", []).append(f)
    # live leagues first, then alphabetical
    ordered = sorted(
        leagues.items(),
        key=lambda kv: (not any(f["live"] for f in kv[1]), kv[0].lower()),
    )
    return render_template("index.html", leagues=ordered, domain=domain,
                           error=error, count=len(fixtures),
                           generated=time.strftime("%H:%M:%S"))


@app.route("/stream/<int:match_id>/<team_link>")
def stream(match_id, team_link):
    domain = request.args.get("d") or DEFAULT_DOMAIN
    page_url = f"https://{domain}/football/{match_id}-{team_link}.html"
    try:
        match, channels = _resolve_cached(page_url)
        error = None
    except Exception as e:
        match, channels, error = {"homeName": "?", "awayName": "?"}, [], str(e)

    for ch in channels:
        ch["proxied"] = _to_proxy("proxy.m3u8", ch["m3u8"])
        ch["title"] = f"{ch.get('label') or 'ch' + str(ch['channel_id'])} · {ch.get('resolution') or '?'}p"

    return render_template("stream.html",
                           match=match,
                           channels=channels,
                           error=error,
                           page_url=page_url,
                           match_id=match_id)


@app.route("/watch/<int:match_id>")
def watch(match_id):
    """Convenience redirect: /watch/<id> -> canonical /stream/<id>/<team_link>."""
    domain = request.args.get("d") or DEFAULT_DOMAIN
    fixture = next((f for f in ball808.get_fixtures(domain) if f["match_id"] == match_id), None)
    if not fixture:
        abort(404)
    return redirect(url_for("stream", match_id=match_id, team_link=fixture["team_link"], d=domain))


@app.route("/multi")
def multi():
    """Grid page for watching up to 4 matches at once (slots live in the browser)."""
    domain = request.args.get("d") or DEFAULT_DOMAIN
    try:
        fixtures = [f for f in ball808.get_fixtures(domain) if f["live"] and f["state"] != -1]
        error = None
    except Exception as e:
        fixtures, error = [], str(e)
    fixtures.sort(key=lambda f: ((f["league"] or "").lower(), f["home"] or ""))
    return render_template("multi.html", fixtures=fixtures, domain=domain, error=error)


@app.route("/api/resolve/<int:match_id>/<team_link>")
def api_resolve(match_id, team_link):
    """JSON channels for one match; used by the multiview page (and scripts)."""
    domain = request.args.get("d") or DEFAULT_DOMAIN
    page_url = f"https://{domain}/football/{match_id}-{team_link}.html"
    try:
        match, channels = _resolve_cached(page_url)
    except Exception as e:
        return {"error": str(e)}, 502
    if not isinstance(match, dict):  # upstream returns "match": null for unknown ids
        return {"error": "match not found"}, 404
    return {
        "match": {"homeName": match.get("homeName"),
                  "awayName": match.get("awayName"),
                  "leagueEn": match.get("leagueEn")},
        "channels": [{
            "id": ch["channel_id"],
            "title": f"{ch.get('label') or 'ch' + str(ch['channel_id'])} · {ch.get('resolution') or '?'}p",
            "proxied": _to_proxy("proxy.m3u8", ch["m3u8"]),
        } for ch in channels],
    }


def _resolve_cached(page_url):
    now = time.time()
    hit = _resolve_cache.get(page_url)
    if hit and now - hit["ts"] < RESOLVE_TTL:
        return hit["match"], hit["channels"]
    match, channels = ball808.resolve(page_url=page_url)
    _resolve_cache[page_url] = {"ts": now, "match": match, "channels": channels}
    return match, channels


@app.route("/proxy.m3u8")
def proxy_m3u8():
    url = request.args.get("url", "")
    if not _allowed_media(url):
        abort(400)

    for attempt in (1, 2):
        try:
            with _http_fetch(url, accept="application/vnd.apple.mpegurl, application/x-mpegURL, */*") as r:
                body = r.read().decode("utf-8", "replace")
                status = r.status
            if status == 403 and attempt == 1:
                continue  # signature rotated; one retry via fresh upstream call below
            rewritten = _rewrite_playlist(body, url)
            return Response(rewritten, content_type="application/vnd.apple.mpegurl",
                            headers={"Cache-Control": "no-store",
                                     "Access-Control-Allow-Origin": "*"})
        except urllib.error.HTTPError as e:
            if e.code == 403 and attempt == 1:
                continue
            return Response(f"upstream error: {e.code}", status=502)
        except Exception as e:
            return Response(f"proxy error: {e}", status=502)
    return Response("upstream 403", status=502)


@app.route("/proxy.ts")
def proxy_ts():
    url = request.args.get("url", "")
    if not _allowed_media(url):
        abort(400)

    fwd = {}
    range_header = request.headers.get("Range")
    if range_header:
        fwd["Range"] = range_header

    try:
        upstream = _http_fetch(url, accept="*/*", extra_headers=fwd)
    except urllib.error.HTTPError as e:
        return Response(f"upstream error: {e.code}", status=e.code)
    except Exception as e:
        return Response(f"proxy error: {e}", status=502)

    def generate():
        try:
            while True:
                chunk = upstream.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            upstream.close()

    headers = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}
    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
        v = upstream.headers.get(h)
        if v:
            headers[h] = v
    content_type = headers.pop("Content-Type", "video/mp2t")
    return Response(stream_with_context(generate()), status=upstream.status,
                    content_type=content_type, headers=headers)


if __name__ == "__main__":
    app.run(host=HOST, port=PORT, threaded=True, debug=False)
