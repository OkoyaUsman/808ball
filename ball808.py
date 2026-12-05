"""
ball808.py — shared library for 808ball/score808 streams and fixtures.

Replicates how 808ball (score808) player pages generate their signed .m3u8
stream URLs, pure Python (no browser), plus the fixture list used by the
site's homepage.

Reverse-engineered chain (verified live 2026-11-17):
  1. GET  dapiab.../api/ftb/detail?d=<domain>&id=<matchId>&lang=1
       -> match info + channels[] (channel.id, leagueId, matchTime_t, matchType)
  2. pssh = AES-128-CBC(key='a46popc82392b2l1', iv='bd7d3d4ba8147bcb',
            pkcs7('<channelId>|<leagueId>|<matchTime_t>|<matchType>|<countryCode>|<isVip 1/0>')).hex()
  3. GET  dapiab.../player/ppvideo?continentCode=..&countryCode=..&ipv=4&isVipOnly=..&pssh=..&skptNum=3rd
       -> JSON [{i,d,r,m,s}]  + response headers ip-src / ip-src-city / ip-src-asnum
  4. decrypt each entry:  vigenere_dec(d, key=i) -> base64_decode -> rot47 -> [8:]
       -> url template 'https://<host>/<AUTH_HEX>/app/c<channelId>.m3u8?p2pRegionCode=..&cdncode=cf'
  5. sign (only when template contains 'cdncode=cf'):
       cid  = nanoid(21) + YYMMDD          (client-generated, stored as fav_cid)
       r    = 6 random chars
       _vis = sha256(f'{r}||{cid}|2|{auth}|{ip-first-two-octets}')
       _vvs = sha256(f'{r}||{cid}|2|{auth}|{ip-src-city}')     e.g. 'AF|NG|Lagos'
       _vas = sha256(f'{r}||{cid}|2|{auth}|{ip-src-asnum}')    e.g. '29465'
       final = template.replace(auth, quote(f'auth={auth}&cid={cid}&_v=2&_r={r}&_vis=..&_vvs=..&_vas=..'))
  6. GET the final URL with Referer https://ppdd20.playaindg12.xyz/ -> #EXTM3U playlist

Fixtures: GET dapiab.../api/merge/schedules?d=<domain>&lang=1 -> {"matchList":[...]}
each with matchId / teamLink / homeName / awayName / leagueEn / matchTime_t /
state / hasChannel ...; canonical page URL is
https://{domain}/football/{matchId}-{teamLink}.html

Dep: pycryptodome
"""

import base64
import hashlib
import json
import random
import re
import string
import time
import urllib.parse
import urllib.request

from Crypto.Cipher import AES

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36")
API = "https://dapiab.aifvfjuf56juh.cfd"
PLAYER_ORIGIN = "https://ppdd20.playaindg12.xyz/"
DEFAULT_DOMAIN = "afr.808ball16.com"
PSSH_KEY = b"a46popc82392b2l1"   # hardcoded in player JS
PSSH_IV = b"bd7d3d4ba8147bcb"   # hardcoded in player JS
NANOID_ALPHABET = "_-0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

# match.state codes (observed): 0 scheduled, 1 live first half, 2 half time,
# 3 live second half, 4 finished, ... treat any of these as "has play".
LIVE_STATES = {1, 2, 3}


def http_get(url, referer, accept="application/json, text/plain, */*"):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": referer, "Accept": accept})
    return urllib.request.urlopen(req, timeout=20)


# ---------- ciphers (faithful ports of the site's JS) ----------

def vigenere_decipher(text, key):
    """text-ciphers Vigenere.Decipher: shifts=(26-k)%26, letters only,
    keystream advances only on A-Za-z, case preserved."""
    shifts = [(26 - (ord(c) - 97)) % 26 for c in key.lower()]
    ki = 0
    out = []
    for ch in text:
        o = ord(ch)
        if 65 <= o <= 90:
            out.append(chr((o - 65 + shifts[ki % len(shifts)]) % 26 + 65)); ki += 1
        elif 97 <= o <= 122:
            out.append(chr((o - 97 + shifts[ki % len(shifts)]) % 26 + 97)); ki += 1
        else:
            out.append(ch)
    return "".join(out)


def rot47(s):
    out = []
    for c in s:
        o = ord(c)
        out.append(chr(o + 47) if 33 <= o <= 79 else chr(o - 47) if 80 <= o <= 126 else c)
    return "".join(out)


def aes_cbc_hex(plaintext, key=PSSH_KEY, iv=PSSH_IV):
    b = plaintext.encode()
    pad = 16 - len(b) % 16
    return AES.new(key, AES.MODE_CBC, iv).encrypt(b + bytes([pad]) * pad).hex()


# ---------- pipeline ----------

def parse_match(page_url=None, match_id=None, domain=None):
    if page_url:
        u = urllib.parse.urlparse(page_url)
        domain = domain or u.netloc
        if not match_id:
            m = re.search(r"/(\d+)-", u.path) or re.search(r"(\d{5,})", u.path)
            match_id = m.group(1)
    if not match_id or not domain:
        raise ValueError("need match id and domain (or a full page url)")
    return str(match_id), domain


def detect_geo():
    """country/continent of the egress IP (server may cross-check pssh)."""
    try:
        with http_get("https://ipapi.co/json/", "https://ipapi.co/") as r:
            j = json.loads(r.read())
            return j["country_code"], j["continent_code"]
    except Exception:
        return "NG", "AF"  # fallback


def get_match_detail(match_id, domain):
    url = f"{API}/api/ftb/detail?d={domain}&id={match_id}&lang=1"
    with http_get(url, f"https://{domain}/") as r:
        return json.loads(r.read())


def get_streams(channel, match, country, continent, skpt_num="3rd", is_vip_user=0):
    pt = (f"{channel['id']}|{match['leagueId']}|{match['matchTime_t']}"
          f"|{match['matchType']}|{country}|{is_vip_user}")
    pssh = aes_cbc_hex(pt)
    url = (f"{API}/player/ppvideo?continentCode={continent}&countryCode={country}"
           f"&ipv=4&isVipOnly={str(channel.get('isVipOnly', False)).lower()}"
           f"&pssh={pssh}&skptNum={skpt_num}")
    with http_get(url, PLAYER_ORIGIN) as r:
        ip_headers = {k.lower(): v for k, v in r.headers.items()}
        return json.loads(r.read()), ip_headers


def decrypt_template(entry):
    x = vigenere_decipher(entry["d"], entry["i"])
    y = base64.b64decode(x).decode("utf-8")
    return rot47(y)[8:]  # first 8 chars are a random throwaway prefix


def mask_ip(ip):
    parts = (ip or "").split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return ".".join(parts[:2])
    return ip


def sign_template(template, ip_headers):
    """Port of the JS '_0x54bb2f' url signer (only for 'cdncode=cf' templates)."""
    if "cdncode=cf" not in template:
        return template
    auth = re.search(r"/([^/]+(?:/app/|/transcode/))", template).group(1) \
             .replace("/app/", "").replace("/transcode/", "")
    cid = "".join(random.choices(NANOID_ALPHABET, k=21)) + time.strftime("%y%m%d")
    r = "".join(random.choices(string.ascii_letters + string.digits, k=6))

    def sig(v):
        return hashlib.sha256(f"{r}||{cid}|2|{auth}|{v}".encode()).hexdigest()

    vis = sig(mask_ip(ip_headers.get("ip-src")))
    vvs = sig(ip_headers.get("ip-src-city"))
    vas = sig(ip_headers.get("ip-src-asnum"))
    blob = urllib.parse.quote(
        f"auth={auth}&cid={cid}&_v=2&_r={r}&_vis={vis}&_vvs={vvs}&_vas={vas}", safe="")
    return template.replace(auth, blob)


def resolve(page_url=None, match_id=None, domain=None,
            country=None, continent=None, skpt_num="3rd"):
    match_id, domain = parse_match(page_url, match_id, domain)
    if not country or not continent:
        country, continent = detect_geo()

    detail = get_match_detail(match_id, domain)
    match = detail["match"]
    results = []
    for channel in detail.get("channels") or []:
        entries, ip_headers = get_streams(channel, match, country, continent, skpt_num)
        for e in entries:
            if not e.get("i") or not e.get("d") or e.get("s") == "xx":
                continue  # 'xx' entries are placeholder/dead hosts
            template = decrypt_template(e)
            results.append({
                "channel_id": channel["id"],
                "label": channel.get("label"),
                "resolution": e.get("r"),
                "kind": e.get("m") or "hls",
                "server": e.get("s"),
                "m3u8": sign_template(template, ip_headers),
                "referer": PLAYER_ORIGIN,
            })
    return match, results


# ---------- fixtures (homepage) ----------

_fixture_cache = {"ts": 0.0, "domain": None, "data": []}
FIXTURE_TTL = 60  # seconds


def get_fixtures(domain=DEFAULT_DOMAIN, ttl=FIXTURE_TTL, force=False):
    """Normalized fixture list for the site's homepage.

    GET {API}/api/merge/schedules?d={domain}&lang=1 -> {"matchList": [...]}.
    Each fixture exposes a ready-made page url under /stream/<id>/<team_link>
    and the canonical site url https://{domain}/football/{matchId}-{teamLink}.html
    """
    now = time.time()
    if (
        not force
        and _fixture_cache["data"]
        and _fixture_cache["domain"] == domain
        and now - _fixture_cache["ts"] < ttl
    ):
        return _fixture_cache["data"]

    url = f"{API}/api/merge/schedules?d={domain}&lang=1"
    with http_get(url, f"https://{domain}/") as r:
        payload = json.loads(r.read())

    fixtures = []
    for m in payload.get("matchList") or []:
        match_id = m.get("matchId")
        team_link = m.get("teamLink") or ""
        if not match_id:
            continue
        state = m.get("state")
        fixtures.append({
            "match_id": match_id,
            "team_link": team_link,
            "home": m.get("homeName"),
            "away": m.get("awayName"),
            "home_score": m.get("homeScore"),
            "away_score": m.get("awayScore"),
            "league": m.get("leagueEn"),
            "league_id": m.get("leagueId"),
            "league_logo": m.get("leagueLogo"),
            "country_code": m.get("countryCode"),
            "kickoff_ts": (m.get("matchTime_t") or 0) / 1000.0,
            "state": state,
            # upstream hasChannel is unreliable (false even when channels exist);
            # 'live' (in-play or flagged) is the useful "stream likely available" signal
            "live": bool(m.get("hasChannel")) or state in LIVE_STATES,
            "has_channel": bool(m.get("hasChannel")),
            "match_type": m.get("matchType"),
            "url": f"https://{domain}/football/{match_id}-{team_link}.html",
            "path": f"/stream/{match_id}/{team_link}",
        })

    fixtures.sort(key=lambda f: (not f["live"], f["kickoff_ts"]))
    _fixture_cache.update({"ts": now, "domain": domain, "data": fixtures})
    return fixtures
