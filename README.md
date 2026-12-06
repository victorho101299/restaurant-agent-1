# Mise — Domain-Specific Agent Harness for Restaurant Management

A prototype multi-tenant AI agent harness engineered for a **one-person company serving 10–25 independent restaurant owners**, with an intentional upgrade path to 100s–1,000s of locations.

## What's Inside

- **Multi-Tenant Control Plane (12 Seeded Restaurants)**: Isolated per-restaurant operational data, custom financial targets (food/labor/prime cost %), autonomy guardrails, and per-tenant monthly LLM budget caps so a solo founder protects SaaS gross margins.
- **4 Restaurant Operations Domains (12 Typed Tools)**:
  1. **Inventory & Purchasing**: Par-level tracking, 72-hour spoilage/expiration alerts, waste logging, and supplier-grouped Purchase Orders (`get_inventory_status`, `create_supplier_purchase_order`, `log_inventory_waste`).
  2. **POS Sales, Prime-Cost P&L & Menu Engineering**: 14-day sales/covers/check analytics, Prime Cost (Food + Labor %) variance alerts, Kasavana & Smith Menu Engineering Matrix (Stars / Plowhorses / Puzzles / Dogs), and gated repricing (`analyze_daily_sales_and_pnl`, `analyze_menu_engineering`, `update_menu_item_price`).
  3. **Staff Scheduling & Labor**: Upcoming shifts, sick callout / open-gap detection, candidate ranking by overtime impact, and SMS coverage dispatch (`get_shift_schedule`, `assign_shift_coverage`).
  4. **Guest Reputation, Reservations & Outreach**: Multi-platform review monitoring (Google/Yelp/OpenTable), tonight's VIP reservation book, gated review replies, and win-back outreach campaigns (`get_guest_reviews`, `get_reservations_overview`, `publish_review_reply`, `launch_guest_outreach_campaign`).
- **Policy Engine & Human-in-the-Loop (HITL) Approval Queue**:
  - Three autonomy modes per restaurant: `advisory`, `copilot`, and `autopilot_bounded`.
  - Dynamic guardrails (PO monetary auto-approve limit, overtime trigger approval, negative ≤3★ review sign-off, mandatory sign-off for menu repricing & mass outreach).
  - Strictly **idempotent** approval creation and execution + immutable `audit_logs` table.
- **Provider-Agnostic LLM Runtime + Zero-Key Demo Mode**:
  - Supports **OpenAI**, **Anthropic**, and **Gemini** via standard env vars (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`).
  - Defaults to `DemoSimulationAdapter` when no API key is set, running the exact same multi-step tool loop, SQLite queries, policy checks, and step traces.
- **Recurring Playbooks & Founder Ops UI**:
  - One-click & scheduled playbooks (`morning_prep_brief`, `nightly_closeout_pnl`, `weekly_menu_engineering`, `guest_reputation_sweep`) runnable per restaurant or across the entire fleet.
  - Onboard new isolated restaurant customers directly from the Founder Control Plane.

## Quickstart

```bash
cd /home/antigravity/mise-harness
source .venv/bin/activate
uvicorn mise.api.app:app --host 0.0.0.0 --port 8000 --reload
```

Open the web UI at `http://localhost:8000` (API OpenAPI docs at `/docs`).

## Running Tests

```bash
cd /home/antigravity/mise-harness
.venv/bin/pytest -v
```

## Scaling Path

See [ARCHITECTURE.md](ARCHITECTURE.md) for the stage-by-stage upgrade path from **10–25 customers** (single VPS + SQLite WAL) to **100+ and 1,000+ restaurants** (PostgreSQL RLS, distributed job workers, real Toast/Square/Sysco/Twilio connectors).
