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

| Variable | Purpose | In production |
|---|---|---|
| `MONGO_URI` | Database address | Secret. Use TLS and a user limited to this one database |
| `MONGO_DB_NAME` | Database name | Separate database per environment |
| `MONGO_TIMEOUT_MS` | Wait before treating the database as down | 3000 is reasonable |
| `PLAINSIGHT_API_URL` | Where the dashboard finds the API | The HTTPS address of the API |
| `OPENROUTER_API_KEY` | Turns on LLM summaries | Secret. **When set, policy text is sent to OpenRouter** |

Keep secrets in the host's secret store or the git-ignored `.env`, never in the extension: anyone
who installs an extension can read its files.

## Before any public deployment

PlainSight is safe to run on one person's computer. It is **not** ready to be public, because the
API has no login: anyone who can reach it can read and delete everybody's history.

Required:

1. **Authentication.** Sign users in (for example with an OAuth/OIDC provider) and verify a
   short-lived token on every route except `/health`.
2. **Ownership.** Store a `user_id` on every analysis, put it first in each index, and filter every
   read, delete and statistic by it. Take it from the verified token, never from the request.
3. **Dashboard login.** Streamlit must sign the user in and pass their token to the API.
4. **HTTPS** for the API and dashboard. The extension's API address is a constant in
   `sidepanel.js` and must be changed to match.
5. **CORS.** Allow only the published extension's ID instead of any extension.
6. **Limits.** Add rate limiting, and a request-size limit at the proxy: the API's own limits apply
   only after a request has been read.
7. **Privacy.** Publish a privacy policy that covers saved history and OpenRouter, set how long
   history is kept, and let users delete all of their data.
