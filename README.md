<p align="center">
  <img src="assets/favicon.svg" width="72" height="72" alt="Daypulse logo" />
</p>

<h1 align="center">Daypulse</h1>
<p align="center"><b>Two-server LangGraph + MCP daily briefing</b></p>

- **Live app:** https://daypulse-ja-hke8angrbmadedgf.westus2-01.azurewebsites.net (free tier, so the first load can take up to a minute)
- **Walkthrough:** [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md), a 10-minute guided tour

Daypulse writes a short morning plan for your day. A **LangGraph** pipeline asks two separate
**Model Context Protocol (MCP)** servers for data in parallel (one for **weather**, one for **tasks**),
then **Claude** turns it into a briefing: the weather, your top priorities, a suggested plan
that moves outdoor tasks when rain is coming, and what's due soon.

- **Streamlit UI**: generate a briefing, tick off tasks, add tasks, and see how the graph ran.
- **FastAPI service**: the same pipeline as a JSON API with interactive docs at `/docs`.
- **Works without an API key**: with no `ANTHROPIC_API_KEY`, a deterministic template writes the briefing.

---

## How it works

```mermaid
flowchart LR
    S([START]) --> P[prepare<br/>city, date, time zone]
    P --> W[fetch_weather]
    P --> T[fetch_tasks]
    W -- MCP over stdio --> WS[(weather_server.py)]
    WS -- HTTPS --> OM[Open-Meteo API]
    T -- MCP over stdio --> TS[(tasks_server.py)]
    TS --> J[(data/tasks.json)]
    W --> C[compose_briefing]
    T --> C
    C -- key set --> CL[Claude]
    C -- no key / error --> TP[Template]
    C --> E([END])
```

1. **prepare** cleans the input and works out "today" in your time zone.
2. **fetch_weather** and **fetch_tasks** run **in parallel**. Each starts its MCP server as a
   subprocess (stdio transport), calls one tool, and stores the JSON result in the graph state.
   If a server fails, the node records the error and the graph keeps going.
3. **compose_briefing** waits for both, then asks Claude to write the briefing from the JSON.
   If Claude isn't configured, declines, or can't be reached, it falls back to the template.

**Why two servers?** Each server owns one data source and knows nothing about the other or about
LangGraph. You could swap the tasks server for one backed by Todoist or Jira, or plug either server
into another MCP client such as Claude Desktop, without touching the graph.

### MCP tools

| Server | Tool | What it does |
|---|---|---|
| `weather_server.py` | `get_weather(city, days=3)` | Current conditions, a 1-7 day forecast, and outdoor flags (rain, snow, hot, cold, windy) |
| | `search_city(city, limit=5)` | Resolve a place name to coordinates. `"Pune, India"` style queries prefer that country |
| `tasks_server.py` | `get_agenda(today, horizon_days=7)` | Open tasks grouped into overdue, due today, upcoming, plus stats |
| | `list_tasks(status="open", tag=None)` | List open, done or all tasks, optionally by tag |
| | `add_task(title, due, priority, tags, estimate_minutes, notes)` | Add a task, with input validation |
| | `complete_task(task_id)` | Mark a task as done |
| | `reset_demo_data()` | Restore the sample tasks |

Weather comes from [Open-Meteo](https://open-meteo.com), which is free and needs no key.
The sample tasks in `data/sample_tasks.json` use `due_offset_days`. Their due dates are worked out
from "today" every time the list is read, so the demo always has something overdue, due today and
coming up, whatever day you run it, without pressing Reset.

**One "today".** `servers/clock.py` is the only place that decides the date. The graph uses it with
the time zone you pick; the tasks server uses it with `DAYPULSE_TIMEZONE` for anything not given a date.

**Safe with simultaneous updates.** Each add, complete or reset holds an exclusive file lock
(`tasks.json.lock`) for the whole read, change and write, so parallel requests never lose a task
or hand out the same id twice. Writes are atomic renames, so reads never see a half-written file.

**Missing weather is "unknown".** If the weather server fails, the briefing never calls the weather
good for outdoor tasks; it says conditions are unknown and suggests checking the forecast.

---

## Project structure

```text
daypulse/
├── assets/favicon.svg        # app icon (Streamlit page icon + FastAPI /favicon.ico)
├── briefing_graph.py         # LangGraph pipeline, MCP client helpers, Claude + template writers
├── streamlit_app.py          # Streamlit UI
├── api.py                    # FastAPI service
├── servers/
│   ├── weather_server.py     # MCP server: Open-Meteo weather
│   └── tasks_server.py       # MCP server: JSON-backed to-do list
├── data/sample_tasks.json    # seed tasks (data/tasks.json is created at runtime)
├── tests/test_daypulse.py    # pytest suite (no network or API key needed)
├── docs/WALKTHROUGH.md        # 10-minute guided tour of the live app
├── .github/workflows/        # GitHub Actions deploy to Azure App Service (on every push to main)
├── requirements.txt
├── Dockerfile                # one image: APP_MODE=streamlit (default) or api
├── .dockerignore
└── .env.example
```

---

## Run it locally

Needs Python 3.11 or newer (developed on 3.13).

```bash
cd daypulse
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # then add your ANTHROPIC_API_KEY (optional)
```

**Streamlit UI**

```bash
streamlit run streamlit_app.py
```

Open http://localhost:8501, type a city, and press **Generate my briefing**.

**FastAPI service**

```bash
uvicorn api:app --reload --port 8000
```

Open http://localhost:8000/docs for the interactive docs.

**Command line**

```bash
python briefing_graph.py "Pune, India" --name Junaid
```

### Configuration

Every setting is optional. Put them in `.env` locally, or in App settings on Azure.

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | (empty) | Enables Claude. Without it, the template writes the briefing |
| `CLAUDE_MODEL` | `claude-haiku-5-5` | Model that writes the briefing. Switch to `claude-opus-5-5` for richer writing |
| `CLAUDE_EFFORT` | `low` | How much the model thinks (`low`, `medium`, `high`). A briefing needs little |
| `DAYPULSE_LLM` | `on` | Set to `off` to force template mode |
| `DAYPULSE_DEFAULT_CITY` | `Bengaluru` | City used when none is given |
| `DAYPULSE_TIMEZONE` | `Asia/Kolkata` | Decides what "today" means (cloud servers usually run in UTC) |
| `DAYPULSE_API_KEY` | (empty) | Secret for the API write routes, sent as `X-API-Key`. **Empty = write routes switched off (503)** |
| `DAYPULSE_BRIEFINGS_PER_MINUTE` | `5` | Briefings allowed per client per minute (IP in the API, browser session in Streamlit) |
| `DAYPULSE_BRIEFINGS_PER_HOUR` | `60` | Briefings allowed per hour across everyone, so the Claude credit can't be drained |
| `DAYPULSE_TASKS_FILE` | `data/tasks.json` | Where the tasks server keeps the live list |
| `DAYPULSE_SEED_FILE` | `data/sample_tasks.json` | Seed data used when the live list doesn't exist yet |
| `DAYPULSE_MCP_TIMEOUT` | `25` | Seconds allowed for one MCP tool call |
| `DAYPULSE_HTTP_TIMEOUT` | `10` | Seconds allowed for one Open-Meteo request |
| `LINKEDIN_URL`, `GITHUB_URL` | `https://www.linkedin.com/in/junaidaftab11/`, `https://github.com/Dj112002` | Footer profile links |
| `APP_MODE`, `PORT` | `streamlit`, `8000` | Docker only: which app to start, and on which port |

The Claude call uses adaptive thinking and low effort. It also sends `fallbacks="default"`: on models
that support server-side fallback (such as `claude-opus-5-5`), the API retries on a fallback model if the
main model declines. Haiku has no fallback model, so a declined request uses the template instead.

---

## API reference

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Service info and endpoint list |
| `GET` | `/health` | Liveness check, shows whether Claude or the template is active |
| `GET` | `/favicon.ico`, `/favicon.svg` | App icon |
| `POST` | `/briefing` | Run the full pipeline (rate-limited, `429` with `Retry-After` when over the limit) |
| `GET` | `/weather?city=&days=` | Weather MCP server: `get_weather` |
| `GET` | `/tasks?status=&tag=` | Tasks MCP server: `list_tasks` |
| `GET` | `/tasks/agenda?today=&horizon_days=` | Tasks MCP server: `get_agenda` |
| `POST` | `/tasks` | Tasks MCP server: `add_task` (needs `X-API-Key`) |
| `POST` | `/tasks/{task_id}/complete` | Tasks MCP server: `complete_task` (needs `X-API-Key`) |

```bash
curl -X POST http://localhost:8000/briefing \
  -H "Content-Type: application/json" \
  -d '{"city": "Pune, India", "name": "Junaid", "timezone": "Asia/Kolkata"}'
```

```bash
curl -X POST http://localhost:8000/tasks \
  -H "Content-Type: application/json" -H "X-API-Key: $DAYPULSE_API_KEY" \
  -d '{"title": "Water the plants", "priority": "low"}'
```

Write routes return `401` for a missing or wrong key, and `503` if the server has no `DAYPULSE_API_KEY`
(they fail closed). The Streamlit demo keeps its own add/complete/reset buttons for visitors, and its
briefing button uses the same rate limits.

The response includes the briefing (Markdown), `source` (`claude` or `template`), the raw weather and
agenda data, any non-fatal `errors`, and a `trace` with the time each graph node took.
Bad input returns `422`, an unknown task id returns `404`, and an unreachable weather service returns `502`.

---

## Use the MCP servers from another client

Both servers are ordinary stdio MCP servers. For example, in Claude Desktop's
`claude_desktop_config.json` (use absolute paths, and the Python from your virtual environment):

```json
{
  "mcpServers": {
    "daypulse-weather": {
      "command": "/path/to/daypulse/.venv/bin/python",
      "args": ["/path/to/daypulse/servers/weather_server.py"]
    },
    "daypulse-tasks": {
      "command": "/path/to/daypulse/.venv/bin/python",
      "args": ["/path/to/daypulse/servers/tasks_server.py"]
    }
  }
}
```

---

## Tests

```bash
pytest -q
```

The tests need no network and no API key. The weather API and Claude are replaced with fakes,
and the tasks MCP server runs for real as a subprocess. They cover the server tools and validation,
the agenda grouping, the full graph (template path, Claude path, refusal fallback, failed servers),
every FastAPI route, the API key and rate limits, missing-weather advice, demo dates that stay
current, and 8 simultaneous adds through separate MCP server processes (no lost tasks, no duplicate ids).
The Azure workflow runs these tests before every deploy; if one fails, nothing is deployed.

---

## Docker

One image runs either app. `APP_MODE` picks which one.

```bash
docker build -t daypulse .

# Streamlit UI on http://localhost:8000
docker run --rm -p 8000:8000 --env-file .env daypulse

# FastAPI on http://localhost:8000/docs
docker run --rm -p 8000:8000 --env-file .env -e APP_MODE=api daypulse
```

The container runs as a non-root user and has a health check
(`/_stcore/health` for Streamlit, `/health` for the API).

---

## Streamlit or FastAPI?

Both are included and share the same pipeline. They do different jobs:

- **Streamlit** is the product a person uses: a page with the briefing, metrics, task buttons and the
  branded footer. **Deploy this one** as the public demo, so a visitor can try it in one click.
- **FastAPI** is for other programs: a mobile app, a cron job that emails the briefing, or another
  service. Use it locally, or deploy it as a second app when something needs to call it.

---

## Deploy to Azure App Service

These steps deploy the **Streamlit UI** to Azure App Service on Linux, using the **Free F1** tier and
GitHub Actions. You do it once in the Azure Portal; after that every push to `main` redeploys.

### 1. Push the code to GitHub

```bash
git init -b main
git add .
git commit -m "Daypulse: two-server LangGraph + MCP daily briefing"
git remote add origin https://github.com/<your-username>/daypulse.git
git push -u origin main
```

`.env` and `data/tasks.json` are in `.gitignore`, so no keys or runtime data get pushed.

### 2. Create the Web App

In the [Azure Portal](https://portal.azure.com): **Create a resource → Web App**, then:

| Setting | Value |
|---|---|
| Resource group | new, e.g. `daypulse-rg` |
| Name | e.g. `daypulse-<your-initials>` |
| Publish | **Code** |
| Runtime stack | **Python 3.13** |
| Operating system | **Linux** |
| Region | one where F1 is available (e.g. West US 2) |
| Pricing plan | new plan, **Free F1** |

Under **Deployment**, turn on **Continuous deployment**, connect GitHub and pick the `daypulse`
repository and the `main` branch. Azure adds a workflow file to the repo and deploys straight away.

### 3. Set the startup command

**Settings → Configuration → General settings**:

- **Startup command**:

  ```text
  python -m streamlit run streamlit_app.py --server.port 8000 --server.address 0.0.0.0 --server.headless true --client.toolbarMode minimal
  ```

- **Web sockets**: **On**. Streamlit's page talks to the server over a WebSocket.

Save. The app restarts.

### 4. Add the app settings

**Settings → Environment variables → App settings**:

| Name | Value |
|---|---|
| `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true` (installs `requirements.txt` on deploy) |
| `ANTHROPIC_API_KEY` | your key (leave out for template mode) |
| `CLAUDE_MODEL` | `claude-haiku-5-5` (or `claude-opus-5-5`) |
| `DAYPULSE_TIMEZONE` | `Asia/Kolkata` |
| `DAYPULSE_TASKS_FILE` | `/home/data/tasks.json` (the `/home` folder survives restarts and redeploys) |
| `DAYPULSE_API_KEY` | only for the FastAPI app: a long random secret (write routes are off without it) |
| `DAYPULSE_BRIEFINGS_PER_MINUTE`, `DAYPULSE_BRIEFINGS_PER_HOUR` | optional; defaults `5` and `60` |
| `LINKEDIN_URL`, `GITHUB_URL` | optional; the footer already links to the profiles set in `streamlit_app.py` |

Click **Apply**. Then open the app's **Default domain** URL from the Overview page.

### 5. Check it

- The first load after a quiet period takes 20-60 seconds, because F1 apps sleep when idle.
- If the page stays blank or keeps reconnecting, check that **Web sockets** is On.
- Logs: **Monitoring → Log stream**.
- F1 includes 60 CPU minutes per day, which is plenty for a demo. Pick **B1** for always-on hosting.

### Optional: deploy the FastAPI service too

Create a second Web App from the same repository with this startup command:

```text
python -m uvicorn api:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=*
```

Use the same app settings. Its docs are then at `https://<api-app-domain>/docs`.

### Optional: run the container instead

To deploy the Docker image, push it to Azure Container Registry and create the Web App with
**Publish: Container**. Set `WEBSITES_PORT=8000`, plus `APP_MODE=api` if you want the API.
