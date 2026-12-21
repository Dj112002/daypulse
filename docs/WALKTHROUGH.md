# Try it yourself: step-by-step walkthrough (about 10 minutes)

- Live app: https://daypulse-ja-hke8angrbmadedgf.westus2-01.azurewebsites.net
- Code: https://github.com/Dj112002/daypulse

## What this app does

Daypulse writes a short plan for your day. You type a city, and a LangGraph pipeline asks two separate MCP
servers for data at the same time: one for the **weather** and one for your **tasks**. Claude then writes a
briefing with the weather, your top priorities, a suggested plan, and what's coming up. If rain is likely, it
suggests moving outdoor tasks.

## Before you start

**On the live site:**

- **The first load can take up to a minute.** The site runs on Azure's free tier, which sleeps when nobody has
  used it for a while.
- The task list is a shared demo list. Other visitors may have ticked off or added tasks. Step 6 shows how to
  reset it.

**Or run it locally** (needs Python 3.11+):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add ANTHROPIC_API_KEY (optional)
streamlit run streamlit_app.py
```

Open http://localhost:8501. Without an API key, a built-in template writes the briefing instead of Claude, and
every step below still works.

## Step 1: Generate your first briefing (1 minute)

1. Leave the city as **Bengaluru**, or type your own. For a common name, add the country, e.g. `Hyderabad, India`.
2. Optionally type your name.
3. Press **Generate my briefing**.

**What to look for:**

- A status line such as **"Briefing ready in 6.2s"**.
- Four numbers: the temperature now, today's high and low, the chance of rain, and how many tasks are due today
  (overdue ones included).
- The briefing has four sections: **Weather**, **Top priorities**, **Suggested plan** and **Coming up**.
- Under the briefing, **"Written by Claude (claude-haiku-5-5)"**. In template mode it says "Template mode" instead.

## Step 2: Check the briefing against the data (2 minutes)

The briefing must only use real data. Check it:

1. Open the **Tasks** tab. Compare it with **Top priorities**: the overdue task (**T-001**) and the high-priority
   task due today (**T-002**) should come first.
2. Every task id in the briefing, like `[T-002]`, should exist in the Tasks tab.
3. Compare the weather sentence with the numbers at the top of the page.

## Step 3: See weather change the plan (2 minutes)

The sample list has two tasks tagged `outdoor`: a **30-minute run** and **groceries**.

1. Try a city where it's raining or snowing today. A quick way to find one: search "weather" for a few places,
   or try a city in the middle of its rainy season.
2. Generate a briefing for it.
3. In **Suggested plan**, the outdoor tasks should be moved, swapped or flagged, with the weather as the reason.
   In a dry city, they stay in the plan as normal.

## Step 4: Manage tasks through the tasks MCP server (2 minutes)

Each button here calls a tool on the tasks MCP server.

1. In the **Tasks** tab, press **Done** next to any task. It disappears from the list, and a note says your tasks
   changed since the briefing was written.
2. Open **Add a task**, enter a title such as `Practise interview answers`, keep the due date as today, choose
   **high**, and press **Add task**. It appears under **Due today** with the next free id.
3. Go back to the top and press **Generate my briefing** again. The new task should now show up in the briefing.

## Step 5: Look inside the pipeline (2 minutes)

1. Open **How it works**. The diagram shows the graph:
   `prepare` → `fetch_weather` and `fetch_tasks` **in parallel** → `compose_briefing`.
2. The **This run** table lists each step and its time in milliseconds. The two fetch steps run at the same time,
   so the total is close to the slower one, not the two added together.
3. Open **Raw MCP data** to see the exact JSON each MCP server returned. This is all Claude was given.

## Step 6: Try the edge cases (1 minute)

1. Type a city that doesn't exist, such as `Atlantisxyz`, and generate. The weather section says the weather is
   unavailable, a warning explains why, and the tasks part of the briefing still works.
2. Clear the city box and press **Generate my briefing**. You're asked to enter a city.
3. In the **Tasks** tab, press **Reset demo tasks** to restore the sample list. The due dates are set relative to
   today, so there is always something overdue, due today and coming up.

## Optional: the JSON API

The same pipeline also runs as a FastAPI service. Locally:

```bash
uvicorn api:app --port 8000
```

Open http://localhost:8000/docs, expand **POST /briefing**, press **Try it out**, and send:

```json
{"city": "Pune, India", "name": "Sam"}
```

The response contains the briefing, the raw weather and agenda data, any warnings, and the per-step timing trace.

## Optional: run the tests

```bash
pytest -q
```

24 tests run in a few seconds, without network access or an API key.
