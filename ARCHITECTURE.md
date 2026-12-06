# Mise Scaling Architecture: From 1-Person Prototype (10–25 Customers) to Scale

Mise is intentionally designed around **low-ops simplicity today** (~$15–$30/mo single-node footprint, zero external brokers required for 10–25 independent restaurants) while keeping every scaling seam cleanly isolated behind typed interfaces.

## Stage 1 — Solo-Founder Cohort (10–25 Restaurants, Current Prototype)

| Layer | Implementation Today | Why It Fits 10–25 Customers |
|---|---|---|
| **Runtime & API** | Single FastAPI + Uvicorn process | Handles ~10–25 owners easily; zero microservice overhead |
| **Database** | SQLite in WAL mode (`mise/db.py`), strict `tenant_id` scoping on all queries | Single file backup via Litestream/S3, <1ms reads, $0 DB hosting |
| **Scheduling** | `InProcessPlaybookRunner` (`mise/harness/playbooks.py`) + cron/systemd timer calling `/api/founder/fleet-playbook` | 25 morning briefs finish in seconds with zero Redis/Celery ops |
| **LLM Routing** | Provider-agnostic `LLMAdapter` (`mise/harness/llm.py`) + per-tenant `monthly_llm_budget_usd` cap | Protects 90%+ SaaS gross margins ($249–$349 MRR vs ~$6–$12 LLM COGS) |
| **Safety** | `PolicyEngine` + `ApprovalRequest` with deterministic daily `idempotency_key` | Prevents runaway POs, accidental overtime, or tone-deaf review replies |
| **Connectors** | `SupplierConnector` / `MessagingConnector` protocols with local simulated adapters | Immediate end-to-end validation before distributor EDI onboarding |

## Stage 2 — Growth Cohort (25–150 Restaurants)

Zero changes to domain logic (`mise/domain/*`) or agent runtime (`mise/harness/runtime.py`):

1. **Database -> Managed PostgreSQL + Row-Level Security (RLS)**:
   - Install `pip install ".[postgres]"` and set `MISE_DATABASE_URL=postgresql+psycopg://...`.
   - Add Alembic migrations and enforce Postgres RLS (`SET LOCAL app.current_tenant_id = :tid`) inside `Database.session()` as defense-in-depth beyond ORM `WHERE tenant_id = ?` scoping.
2. **Real External Connectors**:
   - Implement `ToastPOSConnector` / `SquarePOSConnector` syncing nightly into `daily_sales_metrics` and `menu_items`.
   - Implement `EmailEDISupplierConnector` (formatted PO PDF + vendor email) and `TwilioSMSConnector` / `GoogleBusinessConnector` implementing the existing `SupplierConnector` and `MessagingConnector` protocols.
3. **Owner Auth & Channels**:
   - Add magic-link / Clerk / Supabase Auth mapping owner login -> `tenant_id`.
   - Add WhatsApp/SMS webhook handler forwarding owner texts ("Approve PO", "What was prime cost yesterday?") directly into `AgentRuntime.run()` and `approve_and_execute()`.

## Stage 3 — Multi-Unit & Enterprise Scale (150–1,000+ Locations)

1. **Distributed Playbook Execution**:
   - Swap `InProcessPlaybookRunner` for an **ARQ / Celery / Temporal** worker pool implementing `PlaybookRunner`, enabling timezone-aware 6:00 AM / 10:30 PM schedules, automatic retries with backoff, and per-tenant concurrency limits.
2. **Multi-Location Hierarchy**:
   - Introduce `Organization` (hospitality group) -> many `RestaurantTenant` locations, enabling cross-store inventory transfers and group P&L rollups.
3. **Evaluation & Regression Harness**:
   - Replay real `agent_runs` + `agent_steps` traces against new LLM models before promoting model upgrades across the fleet, tracking tool accuracy, latency, and cost per run.
