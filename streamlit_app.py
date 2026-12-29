"""Daypulse - Streamlit front end.

Run locally:
    streamlit run streamlit_app.py

The page calls the LangGraph pipeline in ``briefing_graph.py``, which talks to
the weather and tasks MCP servers in ``servers/``.
"""

from __future__ import annotations

import base64
import html
import os
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import streamlit as st

from briefing_graph import McpToolError, call_tool, claude_enabled, claude_model, run_briefing
from guard import RateLimiter

# ---------------------------------------------------------------------------
# Profile links - edit these, or set LINKEDIN_URL / GITHUB_URL in the environment.
# ---------------------------------------------------------------------------
LINKEDIN_URL = os.getenv("LINKEDIN_URL", "https://www.linkedin.com/in/junaidaftab11/")
GITHUB_URL = os.getenv("GITHUB_URL", "https://github.com/Dj112002")
AUTHOR_NAME = "Junaid Aftab"

APP_NAME = "Daypulse"
TAGLINE = "Two-server LangGraph + MCP daily briefing"
ROOT = Path(__file__).resolve().parent
FAVICON_PATH = ROOT / "assets" / "favicon.svg"
DEFAULT_CITY = os.getenv("DAYPULSE_DEFAULT_CITY", "Bengaluru")
DEFAULT_TIMEZONE = os.getenv("DAYPULSE_TIMEZONE", "Asia/Kolkata")
PRIORITY_BADGE = {"high": "🔴 high", "medium": "🟠 medium", "low": "🟢 low"}

st.set_page_config(
    page_title=f"{APP_NAME} — {TAGLINE}",
    page_icon=str(FAVICON_PATH),  # assets/favicon.svg, resolved so it works from any working directory
    layout="centered",
)

LINKEDIN_SVG = (
    '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    '<path fill="#0A66C2" d="M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 '
    "1.445-2.136 2.939v5.667H9.351V9h3.414v1.561h.046c.477-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 "
    "4.267 5.455v6.286zM5.337 7.433a2.062 2.062 0 1 1 0-4.125 2.062 2.062 0 0 1 0 4.125zM7.119 "
    "20.452H3.555V9h3.564v11.452zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 "
    '24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.222 0h.003z"/></svg>'
)
GITHUB_SVG = (
    '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    '<path fill="currentColor" d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258'
    ".82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 "
    "17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495."
    "998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303"
    "-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 "
    "2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 "
    "5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 "
    '22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/></svg>'
)

st.markdown(
    """
    <style>
      .dp-header { display: flex; align-items: center; gap: 0.75rem; margin-bottom: 0.25rem; }
      .dp-header img { width: 44px; height: 44px; }
      .dp-header h1 { font-size: 2.1rem; margin: 0; padding: 0; }
      .dp-tagline { color: rgba(128, 128, 128, 0.95); margin: 0 0 1rem 0; }
      .dp-footer {
        margin-top: 3rem; padding-top: 1rem;
        border-top: 1px solid rgba(128, 128, 128, 0.25);
        display: flex; justify-content: center; align-items: center; gap: 0.5rem;
        font-size: 0.875rem; color: rgba(128, 128, 128, 0.95);
      }
      .dp-footer a { display: inline-flex; align-items: center; line-height: 0; padding: 2px;
                     border-radius: 4px; color: inherit; opacity: 0.85; transition: opacity 0.15s; }
      .dp-footer a:hover, .dp-footer a:focus-visible { opacity: 1; }
      .dp-footer a:focus-visible { outline: 2px solid #FF6B6B; outline-offset: 2px; }

      /* Sticky footer: on a short page the footer sits at the bottom of the screen;
         on a long page it follows the content. (6rem top + 2rem bottom padding = 8rem.) */
      [data-testid="stMainBlockContainer"] { padding-bottom: 2rem; }
      [data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] {
        min-height: calc(100vh - 8rem);
        min-height: calc(100dvh - 8rem);
      }
      [data-testid="stElementContainer"]:has(.dp-footer) { margin-top: auto; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def render_header() -> None:
    icon = base64.b64encode(FAVICON_PATH.read_bytes()).decode()
    st.markdown(
        f"""
        <div class="dp-header">
          <img src="data:image/svg+xml;base64,{icon}" alt="" />
          <h1>{APP_NAME}</h1>
        </div>
        <p class="dp-tagline">{html.escape(TAGLINE)}</p>
        """,
        unsafe_allow_html=True,
    )


def render_footer() -> None:
    linkedin = html.escape(LINKEDIN_URL, quote=True)
    github = html.escape(GITHUB_URL, quote=True)
    st.markdown(
        f"""
        <footer class="dp-footer">
          <span>Built by {html.escape(AUTHOR_NAME)}</span>
          <a href="{linkedin}" target="_blank" rel="noopener noreferrer"
             aria-label="{AUTHOR_NAME} on LinkedIn" title="LinkedIn">{LINKEDIN_SVG}</a>
          <a href="{github}" target="_blank" rel="noopener noreferrer"
             aria-label="{AUTHOR_NAME} on GitHub" title="GitHub">{GITHUB_SVG}</a>
        </footer>
        """,
        unsafe_allow_html=True,
    )


def fmt_temp(value: Any) -> str:
    return "–" if value is None else f"{round(float(value))}°C"


@st.cache_resource
def briefing_limiter() -> RateLimiter:
    """One limiter shared by every browser session (each briefing can spend Claude credit)."""
    return RateLimiter()


def session_key() -> str:
    if "client_id" not in st.session_state:
        st.session_state["client_id"] = uuid.uuid4().hex
    return st.session_state["client_id"]


def refresh_agenda() -> None:
    """Re-read the agenda from the tasks MCP server after a change."""
    result = st.session_state.get("result")
    if not result:
        return
    try:
        result["agenda"] = call_tool("tasks", "get_agenda", {"today": result["today"], "horizon_days": 7})
    except McpToolError as exc:
        st.session_state["flash"] = ("error", f"Could not refresh tasks: {exc}")


def run_tasks_tool(tool: str, arguments: dict[str, Any], success: str) -> None:
    try:
        call_tool("tasks", tool, arguments)
    except McpToolError as exc:
        st.session_state["flash"] = ("error", str(exc))
        return
    refresh_agenda()
    st.session_state["flash"] = ("success", success)
    st.session_state["stale"] = True


def show_flash() -> None:
    flash = st.session_state.pop("flash", None)
    if flash:
        kind, message = flash
        (st.success if kind == "success" else st.error)(message)


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def render_form() -> None:
    with st.form("briefing_form", border=True):
        col_city, col_name = st.columns([3, 2])
        city = col_city.text_input("City", value=st.session_state.get("city", DEFAULT_CITY), max_chars=80,
                                   help="Add the country if the name is common, e.g. 'Pune, India'.")
        name = col_name.text_input("Your name (optional)", value=st.session_state.get("name", ""), max_chars=40)
        with st.expander("Options"):
            timezone = st.text_input("Time zone (IANA name)", value=st.session_state.get("timezone", DEFAULT_TIMEZONE),
                                     help="Used to decide what 'today' means, e.g. Asia/Kolkata or Europe/London.")
        submitted = st.form_submit_button("☀️ Generate my briefing", type="primary", width="stretch")

    if submitted:
        if not city.strip():
            st.warning("Please enter a city.")
            return
        st.session_state.update(city=city.strip(), name=name.strip(), timezone=timezone.strip())
        wait = briefing_limiter().check(session_key())
        if wait:
            st.warning(f"Too many briefings right now. Please try again in about {max(1, round(wait))} seconds.")
            return
        with st.status("Running the LangGraph pipeline…", expanded=False) as status:
            st.write("Starting the weather and tasks MCP servers in parallel…")
            try:
                result = run_briefing(city.strip(), name=name.strip(), timezone=timezone.strip() or None)
            except Exception as exc:  # noqa: BLE001 - show any unexpected failure to the user
                status.update(label="Briefing failed", state="error")
                st.error(f"Something went wrong: {exc}")
                return
            status.update(label=f"Briefing ready in {result['elapsed_ms'] / 1000:.1f}s", state="complete")
        st.session_state["result"] = result
        st.session_state["stale"] = False


def render_weather_metrics(result: dict[str, Any]) -> None:
    weather = result.get("weather")
    agenda = result.get("agenda") or {}
    stats = agenda.get("stats") or {}
    cols = st.columns(4)
    if weather:
        current = weather.get("current") or {}
        today = (weather.get("daily") or [{}])[0]
        location = weather.get("location") or {}
        cols[0].metric("Now", fmt_temp(current.get("temperature_c")), help=current.get("description"))
        cols[1].metric("High / Low", f"{fmt_temp(today.get('temperature_max'))} / {fmt_temp(today.get('temperature_min'))}")
        rain = today.get("precipitation_probability_max")
        cols[2].metric("Rain chance", "–" if rain is None else f"{rain}%")
        place = ", ".join(p for p in (location.get("name"), location.get("country")) if p)
        st.caption(f"📍 {place} · {current.get('description', '')} · {result.get('today')}")
    else:
        cols[0].metric("Now", "–")
        cols[1].metric("High / Low", "–")
        cols[2].metric("Rain chance", "–")
    cols[3].metric("Due today", len(agenda.get("due_today") or []) + len(agenda.get("overdue") or []),
                   help=f"{stats.get('open', 0)} open tasks in total")


def render_briefing(result: dict[str, Any]) -> None:
    for note in result.get("errors") or []:
        st.warning(note)
    if st.session_state.get("stale"):
        st.info("Your tasks changed since this briefing was written. Generate it again to update it.")
    with st.container(border=True):
        st.markdown(result["briefing"])
    if result.get("source") == "claude":
        st.caption(f"✍️ Written by Claude ({result.get('model')}) · {result['elapsed_ms'] / 1000:.1f}s end to end")
    else:
        st.caption("📝 Template mode (no LLM). Add ANTHROPIC_API_KEY to have Claude write the briefing.")


def render_task_row(task: dict[str, Any], label: str) -> None:
    col_text, col_button = st.columns([5, 1], vertical_alignment="center")
    meta = [PRIORITY_BADGE.get(task.get("priority"), task.get("priority", "")), label]
    if task.get("estimate_minutes"):
        meta.append(f"~{task['estimate_minutes']} min")
    if task.get("tags"):
        meta.append(" ".join(f"`{t}`" for t in task["tags"]))
    col_text.markdown(f"**{html.escape(task['title'])}** · {task['id']}  \n{' · '.join(m for m in meta if m)}")
    if col_button.button("Done", key=f"done-{task['id']}", help=f"Mark {task['id']} as done"):
        run_tasks_tool("complete_task", {"task_id": task["id"]}, f"Marked {task['id']} as done.")
        st.rerun()


def render_tasks_tab(result: dict[str, Any]) -> None:
    agenda = result.get("agenda")
    if not agenda:
        st.info("Tasks are unavailable right now.")
        return
    groups = [
        ("Overdue", agenda.get("overdue") or [], lambda t: f"{t.get('days_overdue')}d overdue"),
        ("Due today", agenda.get("due_today") or [], lambda t: "today"),
        ("Coming up", agenda.get("upcoming") or [], lambda t: f"in {t.get('days_until_due')}d"),
        ("No due date", agenda.get("no_due_date") or [], lambda t: "no date"),
    ]
    shown = False
    for title, tasks, label in groups:
        if not tasks:
            continue
        shown = True
        st.markdown(f"##### {title} ({len(tasks)})")
        for task in tasks:
            render_task_row(task, label(task))
    if not shown:
        st.success("No open tasks this week. 🎉")
    if agenda.get("later_count"):
        st.caption(f"+ {agenda['later_count']} task(s) due later than {agenda.get('horizon_days', 7)} days from now.")

    with st.expander("➕ Add a task"):
        with st.form("add_task", clear_on_submit=True, border=False):
            title = st.text_input("Title", max_chars=200)
            col_due, col_priority, col_minutes = st.columns(3)
            today = date.fromisoformat(result["today"])
            due = col_due.date_input("Due", value=today, min_value=today - timedelta(days=30))
            priority = col_priority.selectbox("Priority", ["high", "medium", "low"], index=1)
            minutes = col_minutes.number_input("Estimate (min)", min_value=5, max_value=600, value=30, step=5)
            tags = st.text_input("Tags (comma separated)", placeholder="work, outdoor")
            if st.form_submit_button("Add task"):
                if not title.strip():
                    st.warning("Please enter a title.")
                else:
                    run_tasks_tool(
                        "add_task",
                        {
                            "title": title,
                            "due": due.isoformat(),
                            "priority": priority,
                            "estimate_minutes": int(minutes),
                            "tags": [t.strip() for t in tags.split(",") if t.strip()],
                        },
                        f"Added '{title.strip()}'.",
                    )
                    st.rerun()

    if st.button("↺ Reset demo tasks", help="Restore the sample tasks with due dates relative to today"):
        run_tasks_tool("reset_demo_data", {}, "Sample tasks restored.")
        st.rerun()


def render_how_it_works(result: dict[str, Any]) -> None:
    st.markdown(
        """
```text
START ─► prepare ─┬─► fetch_weather ──► weather MCP server ──► Open-Meteo
                  │                                                 │
                  └─► fetch_tasks ────► tasks MCP server ───► tasks.json
                                                                    │
                     compose_briefing ◄─── waits for both ◄─────────┘
                            │
                            ▼
                 Claude (or template) ─► END
```
Each `fetch_*` node starts its own **MCP server** as a subprocess (stdio transport)
and calls one tool. The two fetches run **in parallel**; `compose_briefing` waits for both.
        """
    )
    st.markdown("##### This run")
    rows = [{"node": step["node"], "time (ms)": step["ms"], "detail": step["detail"]} for step in result.get("trace") or []]
    st.dataframe(rows, hide_index=True, width="stretch")
    llm = f"Claude · {claude_model()}" if claude_enabled() else "off (template mode)"
    st.caption(f"LLM: {llm} · Time zone: {result.get('timezone')}")


def render_raw(result: dict[str, Any]) -> None:
    st.markdown("**Weather MCP → `get_weather`**")
    st.json(result.get("weather") or {}, expanded=False)
    st.markdown("**Tasks MCP → `get_agenda`**")
    st.json(result.get("agenda") or {}, expanded=False)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

render_header()
render_form()
show_flash()

result = st.session_state.get("result")
if result:
    render_weather_metrics(result)
    tab_brief, tab_tasks, tab_how, tab_raw = st.tabs(["Briefing", "Tasks", "How it works", "Raw MCP data"])
    with tab_brief:
        render_briefing(result)
    with tab_tasks:
        render_tasks_tab(result)
    with tab_how:
        render_how_it_works(result)
    with tab_raw:
        render_raw(result)
else:
    st.info(
        "Enter your city and press **Generate my briefing**. Daypulse asks a weather MCP server and a "
        "tasks MCP server for data, in parallel, then writes a short plan for your day."
    )

render_footer()
