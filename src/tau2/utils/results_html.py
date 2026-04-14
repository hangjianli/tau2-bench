"""
Convert tau2 results.json into a self-contained HTML report.

Usage:
    # Standalone
    python -m tau2.utils.results_html path/to/results.json

    # Programmatic
    from tau2.utils.results_html import generate_html_report
    generate_html_report(Path("results.json"))
"""

from __future__ import annotations

import html
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


# ── Walmart palette ──────────────────────────────────────────────────────

_BLUE = "#0053e2"
_SPARK = "#ffc220"
_GREEN = "#2a8703"
_RED = "#ea1100"
_GRAY_10 = "#f8f8f8"
_GRAY_50 = "#e0e0e0"
_GRAY_100 = "#9e9e9e"
_GRAY_160 = "#2e2e2e"


# ── Helpers ──────────────────────────────────────────────────────────────

def _esc(text: str | None) -> str:
    """HTML-escape, preserving None as empty string."""
    if text is None:
        return ""
    return html.escape(str(text))


def _fmt_cost(cost: float | None) -> str:
    if cost is None:
        return "—"
    return f"${cost:.4f}"


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    secs = seconds % 60
    return f"{minutes}m {secs:.0f}s"


def _reward_badge(reward: float | None) -> str:
    if reward is None:
        return '<span class="badge badge-gray">—</span>'
    if reward >= 1.0:
        return f'<span class="badge badge-green">✅ {reward:.2f}</span>'
    if reward > 0:
        return f'<span class="badge badge-yellow">⚠️ {reward:.2f}</span>'
    return f'<span class="badge badge-red">❌ {reward:.2f}</span>'


def _tool_call_html(tc: dict) -> str:
    name = _esc(tc.get("name", ""))
    args = tc.get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            pass
    args_str = _esc(json.dumps(args, indent=2)) if isinstance(args, dict) else _esc(str(args))
    return (
        f'<div class="tool-call">'
        f'<span class="tool-name">🔧 {name}</span>'
        f"<pre>{args_str}</pre>"
        f"</div>"
    )


# ── Message rendering ───────────────────────────────────────────────────

def _render_message(msg: dict) -> str:
    role = msg.get("role", "unknown")
    content = msg.get("content")
    tool_calls = msg.get("tool_calls")

    # Parse JSON-wrapped agent messages for cleaner display
    display_content = content
    if content and role == "assistant":
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict) and "message" in parsed:
                display_content = parsed["message"]
        except (json.JSONDecodeError, TypeError):
            pass

    css_class = f"msg msg-{role}"
    label_map = {
        "assistant": "🤖 Agent",
        "user": "👤 Customer",
        "tool": "⚙️ Tool Result",
        "system": "📋 System",
    }
    label = label_map.get(role, role.title())

    parts = [f'<div class="{css_class}"><div class="msg-label">{label}</div>']

    if tool_calls:
        for tc in tool_calls:
            parts.append(_tool_call_html(tc))

    if display_content:
        parts.append(f'<div class="msg-content">{_esc(display_content)}</div>')

    parts.append("</div>")
    return "\n".join(parts)


# ── Section builders ─────────────────────────────────────────────────────

def _build_summary_cards(data: dict) -> str:
    info = data.get("info", {})
    sims = data.get("simulations", [])
    tasks = data.get("tasks", [])

    domain = info.get("environment_info", {}).get("domain_name", "—")
    agent_llm = info.get("agent_info", {}).get("llm", "—")
    user_llm = info.get("user_info", {}).get("llm", "—")
    num_trials = info.get("num_trials", "—")

    total_reward = sum(
        s.get("reward_info", {}).get("reward", 0) for s in sims if s.get("reward_info")
    )
    evaluated = sum(1 for s in sims if s.get("reward_info"))
    avg_reward = total_reward / evaluated if evaluated else 0

    total_agent_cost = sum(s.get("agent_cost", 0) or 0 for s in sims)
    total_user_cost = sum(s.get("user_cost", 0) or 0 for s in sims)
    total_duration = sum(s.get("duration", 0) or 0 for s in sims)

    return f"""
    <div class="cards">
      <div class="card">
        <div class="card-label">Domain</div>
        <div class="card-value">{_esc(str(domain).title())}</div>
      </div>
      <div class="card">
        <div class="card-label">Agent LLM</div>
        <div class="card-value">{_esc(agent_llm)}</div>
      </div>
      <div class="card">
        <div class="card-label">User LLM</div>
        <div class="card-value">{_esc(user_llm)}</div>
      </div>
      <div class="card">
        <div class="card-label">Tasks / Trials</div>
        <div class="card-value">{len(tasks)} / {num_trials}</div>
      </div>
      <div class="card card-highlight">
        <div class="card-label">Avg Reward</div>
        <div class="card-value">{_reward_badge(avg_reward)}</div>
      </div>
      <div class="card">
        <div class="card-label">Agent Cost</div>
        <div class="card-value">{_fmt_cost(total_agent_cost)}</div>
      </div>
      <div class="card">
        <div class="card-label">Total Duration</div>
        <div class="card-value">{_fmt_duration(total_duration)}</div>
      </div>
    </div>
    """


def _build_simulation_section(sim: dict, task: dict | None) -> str:
    task_id = sim.get("task_id", "?")
    trial = sim.get("trial", 0)
    reward_info = sim.get("reward_info", {})
    reward = reward_info.get("reward")
    breakdown = reward_info.get("reward_breakdown", {})
    messages = sim.get("messages", [])
    duration = sim.get("duration")
    termination = sim.get("termination_reason", "—")

    # Task description
    task_desc = ""
    if task:
        desc = task.get("description", {})
        purpose = desc.get("purpose", "")
        scenario = task.get("user_scenario", {}).get("instructions", {})
        reason = scenario.get("reason_for_call", "")
        task_desc = f"""
        <div class="task-info">
          <div class="task-purpose"><strong>Purpose:</strong> {_esc(purpose)}</div>
          {"<div class='task-reason'><strong>Scenario:</strong> " + _esc(reason) + "</div>" if reason else ""}
        </div>
        """

    # Reward breakdown pills
    breakdown_html = " ".join(
        f'<span class="pill">{_esc(k)}: {v:.2f}</span>'
        for k, v in breakdown.items()
    )

    # Messages
    messages_html = "\n".join(_render_message(m) for m in messages)

    return f"""
    <details class="sim-section" open>
      <summary>
        <span class="sim-title">Task {_esc(str(task_id))} · Trial {trial}</span>
        <span class="sim-meta">
          {_reward_badge(reward)}
          <span class="pill pill-outline">{_esc(termination)}</span>
          <span class="pill pill-outline">{_fmt_duration(duration)}</span>
          <span class="pill pill-outline">{_fmt_cost(sim.get("agent_cost"))}</span>
        </span>
      </summary>
      {task_desc}
      {"<div class='breakdown'>Reward breakdown: " + breakdown_html + "</div>" if breakdown_html else ""}
      <div class="conversation">
        {messages_html}
      </div>
    </details>
    """


# ── Main HTML assembly ───────────────────────────────────────────────────

_CSS = f"""
:root {{
  --blue: {_BLUE}; --spark: {_SPARK}; --green: {_GREEN}; --red: {_RED};
  --gray-10: {_GRAY_10}; --gray-50: {_GRAY_50}; --gray-100: {_GRAY_100}; --gray-160: {_GRAY_160};
}}
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family: 'Segoe UI',system-ui,-apple-system,sans-serif; background:var(--gray-10); color:var(--gray-160); line-height:1.5; }}
.header {{ background:var(--blue); color:#fff; padding:1.5rem 2rem; }}
.header h1 {{ font-size:1.5rem; font-weight:600; }}
.header .subtitle {{ opacity:.85; font-size:.9rem; margin-top:.25rem; }}
.container {{ max-width:1100px; margin:0 auto; padding:1.5rem; }}

/* Cards */
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:.75rem; margin-bottom:1.5rem; }}
.card {{ background:#fff; border:1px solid var(--gray-50); border-radius:8px; padding:1rem; text-align:center; }}
.card-label {{ font-size:.75rem; text-transform:uppercase; color:var(--gray-100); letter-spacing:.5px; margin-bottom:.25rem; }}
.card-value {{ font-size:1.1rem; font-weight:600; }}
.card-highlight {{ border-color:var(--blue); border-width:2px; }}

/* Badges & pills */
.badge {{ display:inline-block; padding:.15rem .5rem; border-radius:4px; font-weight:600; font-size:.9rem; }}
.badge-green {{ background:#e6f4e0; color:var(--green); }}
.badge-yellow {{ background:#fff8e0; color:#995213; }}
.badge-red {{ background:#fde8e6; color:var(--red); }}
.badge-gray {{ background:var(--gray-50); color:var(--gray-100); }}
.pill {{ display:inline-block; padding:.1rem .45rem; border-radius:12px; font-size:.75rem; font-weight:500; background:var(--blue); color:#fff; margin-right:.25rem; }}
.pill-outline {{ background:transparent; border:1px solid var(--gray-50); color:var(--gray-160); }}

/* Simulation sections */
.sim-section {{ background:#fff; border:1px solid var(--gray-50); border-radius:8px; margin-bottom:1rem; overflow:hidden; }}
.sim-section summary {{ padding:1rem 1.25rem; cursor:pointer; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:.5rem; }}
.sim-section summary:hover {{ background:var(--gray-10); }}
.sim-title {{ font-weight:600; font-size:1rem; }}
.sim-meta {{ display:flex; align-items:center; gap:.4rem; flex-wrap:wrap; }}
.task-info {{ padding:.75rem 1.25rem; background:var(--gray-10); border-top:1px solid var(--gray-50); font-size:.9rem; }}
.task-reason {{ margin-top:.35rem; }}
.breakdown {{ padding:.5rem 1.25rem; font-size:.85rem; border-top:1px solid var(--gray-50); }}

/* Conversation */
.conversation {{ padding:1rem 1.25rem; border-top:1px solid var(--gray-50); display:flex; flex-direction:column; gap:.75rem; }}
.msg {{ border-radius:8px; padding:.75rem 1rem; max-width:85%; font-size:.9rem; }}
.msg-label {{ font-size:.7rem; font-weight:600; text-transform:uppercase; margin-bottom:.25rem; letter-spacing:.3px; }}
.msg-content {{ white-space:pre-wrap; word-break:break-word; }}
.msg-assistant {{ background:#edf2ff; align-self:flex-start; border:1px solid #c8d6f0; }}
.msg-user {{ background:#fff8e0; align-self:flex-end; border:1px solid #ffe6a0; }}
.msg-tool {{ background:var(--gray-10); align-self:flex-start; border:1px solid var(--gray-50); font-family:monospace; font-size:.8rem; }}
.msg-system {{ background:#f0f0f0; align-self:center; text-align:center; font-style:italic; border:1px solid var(--gray-50); }}

/* Tool calls */
.tool-call {{ background:var(--gray-10); border:1px solid var(--gray-50); border-radius:6px; padding:.5rem .75rem; margin-bottom:.35rem; }}
.tool-name {{ font-weight:600; font-size:.85rem; color:var(--blue); }}
.tool-call pre {{ font-size:.75rem; margin-top:.25rem; white-space:pre-wrap; color:var(--gray-160); }}

/* Footer */
.footer {{ text-align:center; padding:2rem; font-size:.8rem; color:var(--gray-100); }}
"""


def results_to_html(data: dict) -> str:
    """Convert a results dict to a self-contained HTML string."""
    timestamp = data.get("timestamp", "")
    try:
        ts_pretty = datetime.fromisoformat(timestamp).strftime("%B %d, %Y at %I:%M %p")
    except (ValueError, TypeError):
        ts_pretty = timestamp

    info = data.get("info", {})
    domain = info.get("environment_info", {}).get("domain_name", "—")

    # Build task lookup
    tasks_by_id = {str(t["id"]): t for t in data.get("tasks", [])}

    # Simulations
    sims_html = []
    for sim in data.get("simulations", []):
        task = tasks_by_id.get(str(sim.get("task_id")))
        sims_html.append(_build_simulation_section(sim, task))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>tau2 Report — {_esc(domain)} — {_esc(ts_pretty)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="header">
  <h1>tau2-bench Evaluation Report</h1>
  <div class="subtitle">{_esc(domain).title()} domain · {_esc(ts_pretty)}</div>
</div>
<div class="container">
  {_build_summary_cards(data)}
  <h2 style="margin-bottom:.75rem;font-size:1.15rem;">Simulations</h2>
  {"".join(sims_html) or "<p>No simulations found.</p>"}
</div>
<div class="footer">Generated by tau2-bench · Walmart LLM Gateway</div>
</body>
</html>"""


# ── Public API ───────────────────────────────────────────────────────────

def generate_html_report(results_path: Path) -> Path:
    """Read results.json at *results_path* and write an HTML report next to it.

    Returns the path to the generated HTML file.
    """
    results_path = Path(results_path)
    if results_path.is_dir():
        results_path = results_path / "results.json"

    with open(results_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    html_content = results_to_html(data)
    html_path = results_path.with_suffix(".html")

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_content)

    return html_path


# ── CLI entry point ──────────────────────────────────────────────────────

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m tau2.utils.results_html <path/to/results.json>")
        sys.exit(1)

    path = Path(sys.argv[1])
    out = generate_html_report(path)
    print(f"Report written to: {out}")
