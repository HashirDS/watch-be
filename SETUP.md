# Backend Setup

## Prerequisites
- Python 3.10+

## Setup

1. Open a terminal in the backend folder:
   ```
   cd D:\ROBX\Pulseint\sentiment-be
   ```

2. Create and activate a virtual environment (PowerShell):
   ```
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

3. Install dependencies:
   ```
   pip install -r requirements.txt
   ```

4. Create `.env` from `.env.example` and fill in the values.
   - `SECRET_KEY` - any long random string (signs login sessions).
   - `ADMIN_USERNAME` / `ADMIN_PASSWORD` - the first dashboard account, created on first start.
   - `CORS_ORIGINS` - the web addresses allowed to call this API.
   - API keys (`GROQ_API_KEY`, `YOUTUBE_API_KEY`, `GNEWS_API_KEY`, `APIFY_TOKEN`) are optional;
     a source without its key is skipped and shown as failing in `/api/health/sources`.

5. Run the server:
   ```
   python app.py
   ```
   It listens on `http://localhost:5003`. Databases are created automatically.

## Signing in

Every `/api/*` route except `/api/health` needs a session token:

```
POST /api/auth/login   {"username": "...", "password": "..."}   ->  {"token": "..."}
GET  /api/stats        Authorization: Bearer <token>
```

Changing `ADMIN_PASSWORD` later does not change an existing account. To reset, stop the server,
delete the row from the `users` table in `social_analysis.db` (or delete that file), and start again.

## Live data endpoints

| Endpoint | What it returns |
|---|---|
| `/api/trends/timeline?window=15m|1h|6h|24h&source=x_volume` | Per-hashtag volume readings (new reading every 5 minutes) |
| `/api/trends/movers?window=1h` | Rising, falling, new and dropped hashtags |
| `/api/trends/sources` | Latest trends from each source (X, Google Trends, Bluesky, Mastodon, Reddit) |
| `/api/news/latest?minutes=60` | Headlines collected in the last N minutes |
| `/api/news/volume` | Pakistan news volume timeline (GDELT) |
| `/api/world/earthquakes`, `/api/world/events`, `/api/world/disasters` | USGS, NASA EONET, GDACS |
| `/api/health/sources` | Status of every data source |

## Tests

```
pip install -r requirements-dev.txt
python -m pytest
```

Tests use temporary databases and never call the internet.

## Docker

From the PulseInt root (`D:\ROBX\Pulseint`):

```
docker compose build
docker compose up
```

The UI is on http://localhost:4173 and proxies `/api` and `/socket.io` to the API container. Sign in with `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `sentiment-be/.env`.

Docker compose: **UNTESTED** — Docker is not installed on this machine (`docker` is not on PATH), so `docker compose build` / `docker compose up` were not run.

## Presidential Watch

See [PRESIDENTIAL_WATCH.md](PRESIDENTIAL_WATCH.md) for sources, intervals, parser gotchas, and how to edit
the profile, aliases, stopwords and stance cues. The app ships with no profile, so the watch collects
nothing until an operator saves phrases.
