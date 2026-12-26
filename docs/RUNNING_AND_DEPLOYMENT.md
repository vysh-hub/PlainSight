# Running and deploying PlainSight

```
Chrome extension ──POST /policy/analyze──▶ FastAPI ──▶ policy rules (+ optional LLM)
 (side panel)    ──POST /cookies/analyze─▶ backend ──▶ cookie rules
                                              │ only when save = true
                                              ▼
Streamlit dashboard ──GET /analyses, /stats─▶ MongoDB: policy_analyses, cookie_analyses
```

The dashboard talks only to the API, never to MongoDB. The older `polocies`, `cookies` and
`poloci_version` collections are not read or written.

## Run locally (Windows PowerShell, Python 3.10+)

First time only, from the project folder:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

MongoDB must be running on `localhost:27017`; otherwise change `MONGO_URI` in `.env`.

1. Backend: `.venv\Scripts\python -m uvicorn backend.app:app --port 8000`
2. Dashboard, in a second terminal: `.venv\Scripts\python -m streamlit run dashboard.py`
3. Extension: open `chrome://extensions`, turn on Developer mode, choose **Load unpacked** and
   select the `extention` folder. Open a website and click the PlainSight icon.

The API reference is at http://127.0.0.1:8000/docs.

## Tests

```powershell
.venv\Scripts\python -m pytest backend/tests
```

They need a running MongoDB. They use a temporary `plainsight_test_...` database and delete it afterwards.

## Settings

| Variable | Used by | Purpose |
|---|---|---|
| `PLAINSIGHT_ENV` | Backend | `development` (default) or `production`. Always production on Render |
| `PLAINSIGHT_API_TOKEN` | Backend, dashboard | **Secret.** Shared login token, at least 32 characters in production |
| `ALLOWED_EXTENSION_ID` | Backend | The only extension allowed by CORS. See below |
| `MONGO_URI` | Backend | **Secret.** Database address |
| `MONGO_DB_NAME` | Backend | Database name |
| `MONGO_TIMEOUT_MS` | Backend | Wait before treating the database as down |
| `OPENROUTER_API_KEY` | Backend, optional | **Secret.** Turns on LLM summaries. **Policy text is then sent to OpenRouter** |
| `PLAINSIGHT_API_URL` | Dashboard | Address of the backend |

The backend reads environment variables or the git-ignored `.env`. The dashboard reads Streamlit
Secrets first, then the same places. Never commit a secret or put one in the extension's files.

## How login works

Every route except `/` and `/health` needs the header `Authorization: Bearer <token>`; anything else
gets a 401. In production the backend refuses to start without a token. In development login is off
until you set one, so running locally needs no setup.

In the extension, open **Connection settings**, enter the backend URL, dashboard URL and token, and
choose **Save Settings**. The token is kept in `chrome.storage.local`, which is not encrypted: anyone
with access to your Chrome profile could read it. To replace a leaked token, change it on Render, in
Streamlit Secrets and in the extension. The old one stops working when the backend restarts.

### The extension ID

`ALLOWED_EXTENSION_ID` is the 32-letter ID shown at `chrome://extensions`. For an unpacked extension
Chrome derives it from the folder's location, so it changes if you move the folder or use another
computer; update the variable when that happens. To keep one ID everywhere, add a `key` to
`manifest.json`: https://developer.chrome.com/docs/extensions/reference/manifest/key

A wrong ID does not stop PlainSight itself, because Chrome lets an extension reach any site listed in
its `host_permissions` whatever CORS says. The setting is an extra layer that keeps other pages from
reading responses. The token is what keeps other people out.

## Deploying the single-owner demo

**1. MongoDB Atlas.** Create a cluster and a database user limited to `readWrite` on one new, empty
database. Percent-encode special characters in its password. Do not copy the old `polocies`,
`cookies` or `poloci_version` collections: they hold raw policy text and cookie values.

**2. Token.** Create one and keep it in a password manager:

```powershell
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(32))"
```

**3. Render.** Create a Python web service from the repository:

| Setting | Value |
|---|---|
| Root directory | leave blank |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn backend.app:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/health` |
| Environment variables | `PYTHON_VERSION` = `3.12.6`, `PLAINSIGHT_ENV` = `production`, `PLAINSIGHT_API_TOKEN`, `ALLOWED_EXTENSION_ID`, `MONGO_URI`, `MONGO_DB_NAME`, `MONGO_TIMEOUT_MS` |

Add the service's outbound IP ranges (Connect > Outbound) to the Atlas IP access list, then check:

```powershell
curl.exe https://<your-service>.onrender.com/health        # must include "database":"up"
curl.exe -i https://<your-service>.onrender.com/analyses   # must be 401
```

`/health` returns 200 even when the database is down, so read the `database` value. A free service
sleeps when idle and takes about a minute to answer its first request.

**4. Streamlit Community Cloud.** Deploy `dashboard.py` with Python 3.12 and add to Secrets:

```toml
PLAINSIGHT_API_URL = "https://<your-service>.onrender.com"
PLAINSIGHT_API_TOKEN = "<the token>"
```

**Then restrict who can view the app** (Settings > Sharing > Only specific people can view this app).
The dashboard uses the token on behalf of every visitor, so a public dashboard shows your history to
anyone with the link.

**5. Extension.** Reload it at `chrome://extensions` and fill in **Connection settings**.

## Not suitable for multiple users

Everyone with the token shares one history and can delete it. Before inviting other people, add user
accounts and store an owner on every analysis. Before a wider launch, also add rate limiting, a
request-size limit at the proxy, a privacy policy and a retention period.
