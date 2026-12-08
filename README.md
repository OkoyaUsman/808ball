# 808ball

A small self-hosted web app that lists today's [808ball/score808](https://afr.808ball16.com/) fixtures and plays the live streams in your browser.

The site's stream URLs are signed, expire quickly, and the CDN rejects requests without a specific `Referer` header. This app handles all of that server-side:

- pure-Python port of the site's stream-URL generation (AES-128-CBC pssh,
Vigenère/rot47 decryption, SHA-256 per-IP URL signing)
- a Flask proxy on `127.0.0.1:8000` rewrites every `.m3u8` playlist and
`.ts` segment through itself, attaching the required `Referer`
- hls.js player in the browser, so everything is same-origin

![808ball-stream-page](templates/screenshot.png)

## Features

- **Fixture homepage** — today's matches grouped by league with live badges and scores
- **Stream page** — channel switcher (Live1/2/3, resolutions), auto-refresh
- **Local proxy** — playlist rewriting + segment passthrough (Range-aware)

## Setup

```bash
pip install -r requirements.txt   # flask, pycryptodome
python3 app.py                        # http://127.0.0.1:8000/
```

Requires Python 3.10+.

## Usage

- `http://127.0.0.1:8000/` - fixture list; click a match to open the player, or `+` to add it to multiview
- `http://127.0.0.1:8000/multi` - multiview grid: watch up to 6 matches at once (3×2, grid persists in the browser)
- `http://127.0.0.1:8000/stream/<matchId>/<teamLink>` - direct stream page
- `http://127.0.0.1:8000/watch/<matchId>` - redirect to canonical stream page

## How it works

```
browser (hls.js)
    │  same-origin
    ▼
Flask 127.0.0.1:8000
    ├── /api → dapiab…/api/merge/schedules        (fixtures)
    ├── resolve() → dapiab…/player/ppvideo        (AES/Vigenère/rot47/SHA-256 chain)
    ├── /proxy.m3u8 → rewrites playlist URIs to /proxy.ts
    └── /proxy.ts   → streams segments with Referer: https://ppdd20.playaindg12.xyz/
```

Stream signatures are bound to the server's egress IP (`_vis`/`_vvs`/`_vas`),
so run the app on the same network your browser uses.

## Files

| file         | purpose                                              |
| ------------ | ---------------------------------------------------- |
| `ball808.py` | library: ciphers, signing pipeline, `get_fixtures()` |
| `app.py`     | Flask server, routes, proxy                          |
| `templates/` | homepage + player UI (hls.js)                        |

## Notes

- For personal use. Streams belong to their respective rights holders.
- Upstream endpoint/keys were current as of December 2026 and may rotate.
- Fixture list is "today only" - the schedule API rejects date parameters.
