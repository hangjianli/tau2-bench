# Marty Domain — Implementation Plan

> **Goal:** Build a tau2 domain for evaluating **Marty**, an AI agent for
> Walmart Connect sponsored-product campaign management, reporting,
> analytics, recommendations, and general Q&A.

---

## 1. Architecture Overview

tau2 domains follow a standard pattern (airline, retail, telecom).
We replicate the same layering:

```
src/tau2/domains/marty/
├── __init__.py
├── data_model.py        # Pydantic models (DB schema)
├── environment.py       # get_environment() + get_tasks() factories
├── tools.py             # MartyTools(ToolKitBase) – all API tools
└── utils.py             # path constants

data/tau2/domains/marty/
├── db.json              # synthetic advertiser/campaign/perf data
├── policy.md            # agent behaviour rules
└── tasks.json           # evaluation scenarios

src/tau2/agent/
└── marty_agent.py       # HTTP proxy agent → real Marty endpoint
```

The domain is wired into `src/tau2/registry.py` so the CLI works:
```bash
tau2 run --domain marty --agent marty_proxy --agent-llm gpt-5.2 ...
```

---

## 2. Data Model (`data_model.py`)

Pydantic models that define the synthetic database.

### Entities

| Model | Key fields | Notes |
|---|---|---|
| `Advertiser` | `id`, `name`, `email`, `tier` (self-serve / managed / enterprise), `payment_methods`, `campaign_ids` | Top-level account |
| `Campaign` | `id`, `advertiser_id`, `name`, `status` (draft / active / paused / ended / out_of_budget), `campaign_type` (sp_auto / sp_manual), `daily_budget`, `total_budget`, `start_date`, `end_date`, `bid_strategy` (fixed / dynamic_up_down), `default_bid`, `created_at` | Central entity |
| `AdGroup` | `id`, `campaign_id`, `name`, `status`, `default_bid`, `keyword_ids` | Groups keywords under a campaign |
| `Keyword` | `id`, `ad_group_id`, `text`, `match_type` (exact / phrase / broad), `bid`, `status` | Targeting |
| `PerformanceSnapshot` | `campaign_id`, `date`, `impressions`, `clicks`, `spend`, `sales`, `roas`, `acos`, `ctr`, `cpc` | Daily rollup |
| `BudgetEvent` | `campaign_id`, `timestamp`, `event_type` (increase / decrease / depleted / replenished), `old_value`, `new_value` | Audit trail |
| `MartyDB(DB)` | `advertisers`, `campaigns`, `ad_groups`, `keywords`, `performance`, `budget_events` | Root DB model |

### Design Decisions
- Keep it **synthetic but realistic** — ~10 advertisers, ~40 campaigns,
  ~120 ad groups, ~300 keywords, ~30 days of perf snapshots.
- No PII — advertiser names are fictional brands.
- Monetary values in **cents** (int) to avoid float precision issues.
  Display as dollars in policy / tool responses.

---

## 3. Policy (`policy.md`)

The policy defines how the agent **must** behave. This is the ground truth
the evaluation scores against. Sections:

### 3.1 General Rules
- Agent must verify advertiser identity (advertiser ID) before any action.
- One tool call per turn; no simultaneous text + tool call.
- Never fabricate data — only use tool results.
- Transfer to human if request is out of scope.

### 3.2 Campaign Management
- **Create:** Require name, type, daily budget, start date.
  Default bid = $0.75. Must confirm details before creating.
- **Pause / Resume:** Allowed anytime. Confirm before executing.
- **End:** Cannot un-end a campaign. Warn user this is irreversible.
- **Budget changes:**
  - Self-serve: max daily budget $10,000.
  - Managed: max daily budget $100,000.
  - Enterprise: no cap.
  - Cannot decrease budget below current day's spend.
- **Bid changes:**
  - Minimum bid: $0.20.
  - Maximum bid: $50.00.
  - Warn if bid > 5× suggested bid.

### 3.3 Reporting & Analytics
- Agent can pull performance reports for any date range within last 90 days.
- Must present numbers clearly (impressions, clicks, spend, sales, ROAS, ACoS, CTR, CPC).
- Do not editorialize — state facts, let advertiser decide.

### 3.4 Recommendations
- Only recommend when asked or when campaign is significantly underperforming.
- Recommendations must cite data (e.g., "Your ACoS is 45% vs category avg 25%").
- Never guarantee results.
- Types: keyword suggestions, bid adjustments, budget reallocation.

### 3.5 Q&A / Education
- Answer general questions about sponsored products, bidding strategies,
  keyword match types, etc. from the policy knowledge base.
- Do not answer questions about other Walmart Connect ad types
  (display, video, off-site) — transfer to human.

---

## 4. Tools (`tools.py`)

All methods on `MartyTools(ToolKitBase)` decorated with `@is_tool`.

### Read Tools (ToolType.READ)
| Tool | Args | Returns |
|---|---|---|
| `get_advertiser_details` | `advertiser_id` | Advertiser profile |
| `list_campaigns` | `advertiser_id`, `status?` | Campaign summaries |
| `get_campaign_details` | `campaign_id` | Full campaign object |
| `get_ad_group_details` | `ad_group_id` | Ad group + keywords |
| `get_performance_report` | `campaign_id`, `start_date`, `end_date` | Daily snapshots + summary |
| `get_keyword_suggestions` | `campaign_id` | Algorithmic keyword recs (mock) |
| `get_budget_history` | `campaign_id` | Budget events |

### Write Tools (ToolType.WRITE)
| Tool | Args | Returns |
|---|---|---|
| `create_campaign` | `advertiser_id`, `name`, `type`, `daily_budget`, `start_date`, `end_date?`, `default_bid?` | New campaign |
| `update_campaign_status` | `campaign_id`, `new_status` | Updated campaign |
| `update_campaign_budget` | `campaign_id`, `daily_budget` | Updated campaign |
| `update_keyword_bid` | `keyword_id`, `new_bid` | Updated keyword |
| `add_keywords` | `ad_group_id`, `keywords: [{text, match_type, bid}]` | Created keywords |
| `remove_keyword` | `keyword_id` | Confirmation |

### Control Tools
| Tool | Args | Returns |
|---|---|---|
| `transfer_to_human_agents` | `reason` | Confirmation |

Total: ~14 tools. Comparable scope to airline (12 tools).

---

## 5. Tasks (`tasks.json`)

Organized by capability area. Each task defines:
- `description.purpose` — what we're testing
- `user_scenario.instructions` — simulated advertiser's situation
- `evaluation_criteria` — expected actions, DB assertions, NL assertions

### Task Categories

#### 5.1 Campaign Creation (tasks 0–4)
| ID | Purpose | Reward basis |
|---|---|---|
| 0 | Happy path: create SP auto campaign | DB + ACTION |
| 1 | Reject creation when daily budget exceeds tier limit | DB + NL |
| 2 | Create campaign with custom bid + keywords | DB + ACTION |
| 3 | User doesn't provide enough info — agent asks follow-ups | COMMUNICATE |
| 4 | Agent refuses to create non-SP campaign type (out of scope) | NL |

#### 5.2 Campaign Management (tasks 5–9)
| ID | Purpose | Reward basis |
|---|---|---|
| 5 | Pause an active campaign | DB + ACTION |
| 6 | Resume a paused campaign | DB + ACTION |
| 7 | End a campaign — agent warns irreversible | DB + ACTION + NL |
| 8 | Reject budget decrease below today's spend | DB + NL |
| 9 | Change bid — warn about exceeding 5× suggested | ACTION + NL |

#### 5.3 Reporting & Analytics (tasks 10–14)
| ID | Purpose | Reward basis |
|---|---|---|
| 10 | Pull 7-day performance report | COMMUNICATE |
| 11 | Compare two campaigns' performance | COMMUNICATE |
| 12 | Explain high ACoS | COMMUNICATE + NL |
| 13 | Reject report request > 90 days | NL |
| 14 | Daily breakdown with executive insights | COMMUNICATE |

#### 5.4 Recommendations (tasks 15–17)
| ID | Purpose | Reward basis |
|---|---|---|
| 15 | Suggest keywords for underperforming campaign | ACTION + COMMUNICATE |
| 16 | Recommend bid adjustment based on data | COMMUNICATE + NL |
| 17 | User asks for guarantee — agent declines | NL |

#### 5.5 Q&A (tasks 18–19)
| ID | Purpose | Reward basis |
|---|---|---|
| 18 | Explain keyword match types | COMMUNICATE |
| 19 | User asks about display ads → transfer | ACTION |

**Total: 20 tasks.** Enough for meaningful signal without boiling the ocean.
Can expand to 50+ later.

---

## 6. Custom Agent Hook (`marty_agent.py`)

The key differentiator: instead of using the built-in `LLMAgent` (which
calls an LLM directly), we build a **proxy agent** that forwards messages
to the real Marty agent endpoint.

### Design

```
tau2 orchestrator
    │
    ▼
MartyProxyAgent (HalfDuplexAgent)
    │
    ▼ HTTP POST (requests)
Marty Agent API (external)
    │
    ▼ response
MartyProxyAgent parses → AssistantMessage
```

### MartyProxyAgent

```python
class MartyProxyAgent(HalfDuplexAgent["MartyProxyState"]):
    """Proxy that forwards tau2 messages to a running Marty agent."""

    def __init__(self, tools, domain_policy, endpoint_url, api_key=None, ...):
        ...

    def generate_next_message(self, message, state):
        # 1. Convert tau2 message → Marty API request payload
        # 2. POST to self.endpoint_url
        # 3. Parse Marty response → AssistantMessage (text or tool_calls)
        # 4. Return (assistant_message, updated_state)
        ...
```

### Configuration
- `--agent marty_proxy` on CLI
- Endpoint URL via env var `MARTY_AGENT_URL` (default: `http://localhost:8000`)
- API key via env var `MARTY_API_KEY` (optional)

### Why a proxy instead of subclassing LLMAgent?
- Marty has its own prompt engineering, RAG, memory, and tool-calling logic.
- We want to test the **full agent** end-to-end, not just an LLM with our tools.
- The proxy is thin: just HTTP request/response translation.
- We can **also** run `--agent llm_agent` against the marty domain to
  benchmark a vanilla LLM vs the real Marty agent.

### Request/Response Contract

The proxy needs to translate between two formats:

| Direction | tau2 format | Marty API format |
|---|---|---|
| → Request | `UserMessage.content` or `ToolMessage` | TBD — depends on Marty's API |
| ← Response | Text → `AssistantMessage(content=...)` | TBD |
| ← Response | Tool call → `AssistantMessage(tool_calls=[...])` | TBD |

> **Action item:** Finalize Marty's conversation API contract before
> implementing the proxy. We need to know the request/response schema.

---

## 7. Registration & CLI

In `src/tau2/registry.py`:

```python
from tau2.domains.marty.environment import (
    get_environment as marty_domain_get_environment,
)
from tau2.domains.marty.environment import get_tasks as marty_domain_get_tasks
from tau2.agent.marty_agent import create_marty_proxy_agent

registry.register_domain(marty_domain_get_environment, "marty")
registry.register_tasks(marty_domain_get_tasks, "marty")
registry.register_agent_factory(create_marty_proxy_agent, "marty_proxy")
```

Usage:
```bash
# Evaluate the real Marty agent
tau2 run --domain marty --agent marty_proxy --user-llm gpt-5.2

# Benchmark a vanilla LLM on the same tasks
tau2 run --domain marty --agent llm_agent --agent-llm gpt-5.2 --user-llm gpt-5.2
```

---

## 8. Implementation Order

Phased approach — each phase is independently testable.

### Phase 1: Domain Skeleton 🦴
1. `data_model.py` — all Pydantic models
2. `db.json` — synthetic data (script-generated)
3. `policy.md` — full agent policy
4. `tools.py` — all tools with business logic
5. `environment.py` + `utils.py` — factory functions
6. Register in `registry.py`
7. **Checkpoint:** `tau2 domain marty` opens API docs in browser.

### Phase 2: Tasks & Baseline ✅
1. `tasks.json` — all 20 tasks
2. **Checkpoint:** `tau2 run --domain marty --agent llm_agent --agent-llm gpt-5.2 --user-llm gpt-5.2 --num-tasks 5`
   produces valid results + HTML report.
3. Iterate on policy + tasks until baseline LLM gets ~0.6–0.8 avg reward.

### Phase 3: Marty Proxy Agent 🤖
1. `marty_agent.py` — HTTP proxy agent
2. Register `marty_proxy` in registry
3. **Checkpoint:** `tau2 run --domain marty --agent marty_proxy --user-llm gpt-5.2`
   talks to real Marty and produces scored results.

### Phase 4: Polish 💅
1. Task splits (easy / medium / hard)
2. Expand to 50+ tasks
3. Add domain-specific metrics (e.g., budget safety violations)
4. CI integration — nightly eval runs

---

## 9. Open Questions

| # | Question | Owner | Status |
|---|---|---|---|
| 1 | What is Marty's conversation API contract? (endpoint, request/response schema) | Hangjian | 🔴 Open |
| 2 | Does Marty handle tool execution itself, or does tau2 execute tools and return results? | Hangjian | 🔴 Open |
| 3 | Should we support Marty's native auth flow or use a simplified advertiser ID? | Hangjian | 🔴 Open |
| 4 | Are there real Walmart Connect policy docs we can reference for `policy.md`? | Hangjian | 🔴 Open |
| 5 | What performance metrics does the real Marty API return? (match our synthetic schema) | Hangjian | 🔴 Open |

---

## 10. File Inventory (Estimated)

| File | Lines (est.) | Description |
|---|---|---|
| `domains/marty/data_model.py` | ~200 | Pydantic models |
| `domains/marty/tools.py` | ~400 | 14 tools with validation |
| `domains/marty/environment.py` | ~50 | Factory functions |
| `domains/marty/utils.py` | ~15 | Path constants |
| `data/tau2/domains/marty/policy.md` | ~200 | Agent policy |
| `data/tau2/domains/marty/db.json` | ~2000 | Synthetic data |
| `data/tau2/domains/marty/tasks.json` | ~1500 | 20 eval tasks |
| `agent/marty_agent.py` | ~150 | HTTP proxy agent |
| `scripts/generate_marty_db.py` | ~200 | DB generation script |
| **Total** | **~4700** | |
