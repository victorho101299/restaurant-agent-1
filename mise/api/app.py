from __future__ import annotations

import base64
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from mise.api.schemas import (
    AgentChatRequest,
    ApprovalDecisionRequest,
    FleetPlaybookRequest,
    LoginRequest,
    PlaybookRunRequest,
    ShiftCreateRequest,
    ShiftUpdateRequest,
    StaffCreateRequest,
    StaffUpdateRequest,
    TenantCreateRequest,
    TenantPolicyUpdateRequest,
    VoiceTranscribeRequest,
)
from mise.auth import (
    SESSION_COOKIE_NAME,
    AuthPrincipal,
    authenticate_user,
    create_session,
    resolve_session_token,
    revoke_session_token,
)
from mise.config import Settings, get_settings
from mise.connectors.interfaces import get_default_connectors
from mise.db import Database, get_database
from mise.domain import analytics, guests, inventory, scheduling
from mise.harness.playbooks import PLAYBOOKS, InProcessPlaybookRunner
from mise.harness.policy import approve_and_execute, reject_approval
from mise.harness.registry import build_default_registry
from mise.harness.runtime import AgentRuntime
from mise.models import (
    AgentRun,
    ApprovalRequest,
    AuditLog,
    OutreachCampaign,
    PurchaseOrder,
    RestaurantTenant,
    UserAccount,
    WasteLog,
)
from mise.seed import ensure_owner_account, provision_tenant_sample_data, seed_cohort_if_empty

import uuid

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if slug:
        return slug[:48]
    return f"store-{uuid.uuid4().hex[:6]}"


def _extract_raw_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    return request.cookies.get(SESSION_COOKIE_NAME)


def _serialize_tenant(t: RestaurantTenant) -> dict[str, Any]:
    return {
        "id": t.id,
        "slug": t.slug,
        "name": t.name,
        "owner_name": t.owner_name,
        "owner_email": t.owner_email,
        "concept": t.concept,
        "city": t.city,
        "timezone": t.timezone,
        "seats": t.seats,
        "pos_provider": t.pos_provider,
        "target_food_cost_pct": t.target_food_cost_pct,
        "target_labor_cost_pct": t.target_labor_cost_pct,
        "target_prime_cost_pct": t.target_prime_cost_pct,
        "autonomy_mode": t.autonomy_mode,
        "auto_approve_po_limit": t.auto_approve_po_limit,
        "require_approval_for_guest_comms": t.require_approval_for_guest_comms,
        "require_approval_for_overtime": t.require_approval_for_overtime,
        "llm_provider": t.llm_provider,
        "monthly_llm_budget_usd": t.monthly_llm_budget_usd,
        "monthly_llm_spend_usd": round(t.monthly_llm_spend_usd, 4),
        "monthly_plan_mrr_usd": t.monthly_plan_mrr_usd,
        "status": t.status,
        "login_url": f"/r/{t.slug}/login",
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


_WRITE_TOOL_NAMES = frozenset(
    {
        "create_supplier_purchase_order",
        "log_inventory_waste",
        "update_menu_item_price",
        "add_staff_member",
        "assign_shift_coverage",
        "schedule_staff_shift",
        "reassign_staff_shift",
        "remove_staff_shift",
        "publish_review_reply",
        "launch_guest_outreach_campaign",
    }
)
_KNOWN_DOMAINS = frozenset({"inventory", "analytics", "scheduling", "guests"})


def _serialize_run(run: AgentRun, include_steps: bool = True) -> dict[str, Any]:
    domains_touched: list[str] = []
    domains_mutated: list[str] = []
    updated_shift_dates: list[str] = []
    pending_approval_ids: list[str] = []
    pending_approvals: list[dict[str, Any]] = []
    actions_executed_count = 0
    for st in run.steps or []:
        if st.step_type != "tool_call":
            continue
        dom = st.tool_domain
        if dom in _KNOWN_DOMAINS and dom not in domains_touched:
            domains_touched.append(dom)
        if st.policy_decision == "require_approval" and isinstance(st.result_json, dict):
            apr_id = st.result_json.get("approval_id")
            if isinstance(apr_id, str) and apr_id and apr_id not in pending_approval_ids:
                pending_approval_ids.append(apr_id)
                pending_approvals.append(
                    {
                        "id": apr_id,
                        "title": st.result_json.get("title") or "待老闆批核操作",
                        "policy_reason": st.result_json.get("policy_reason") or "觸發風控護欄，須老闆授權覆寫。",
                        "estimated_dollar_impact": float(st.result_json.get("estimated_dollar_impact") or 0.0),
                        "domain": dom or "operations",
                        "already_queued_today": bool(st.result_json.get("already_queued_today")),
                    }
                )
        if st.tool_name in _WRITE_TOOL_NAMES and st.policy_decision == "allow":
            actions_executed_count += 1
            if dom in _KNOWN_DOMAINS and dom not in domains_mutated:
                domains_mutated.append(dom)
            if dom == "scheduling" and isinstance(st.result_json, dict):
                s_date = st.result_json.get("shift_date")
                if isinstance(s_date, str) and s_date and s_date not in updated_shift_dates:
                    updated_shift_dates.append(s_date)

    return {
        "id": run.id,
        "tenant_id": run.tenant_id,
        "trigger_type": run.trigger_type,
        "playbook_name": run.playbook_name,
        "user_prompt": run.user_prompt,
        "final_response": run.final_response,
        "provider_used": run.provider_used,
        "model_used": run.model_used,
        "status": run.status,
        "steps_count": run.steps_count,
        "approvals_created": run.approvals_created,
        "approvals_pending_count": len(pending_approval_ids),
        "pending_approval_ids": pending_approval_ids,
        "pending_approvals": pending_approvals,
        "actions_executed_count": actions_executed_count,
        "domains_touched": domains_touched,
        "domains_mutated": domains_mutated,
        "updated_shift_dates": updated_shift_dates,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "estimated_cost_usd": run.estimated_cost_usd,
        "latency_ms": run.latency_ms,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "steps": [
            {
                "id": st.id,
                "step_index": st.step_index,
                "step_type": st.step_type,
                "tool_name": st.tool_name,
                "tool_domain": st.tool_domain,
                "policy_decision": st.policy_decision,
                "arguments": st.arguments_json,
                "result": st.result_json,
                "duration_ms": st.duration_ms,
            }
            for st in (run.steps or [])
        ]
        if include_steps
        else [],
    }


def _serialize_approval(a: ApprovalRequest) -> dict[str, Any]:
    return {
        "id": a.id,
        "tenant_id": a.tenant_id,
        "run_id": a.run_id,
        "tool_name": a.tool_name,
        "domain": a.domain,
        "risk_level": a.risk_level,
        "title": a.title,
        "summary": a.summary,
        "policy_reason": a.policy_reason,
        "estimated_dollar_impact": a.estimated_dollar_impact,
        "arguments": a.arguments_json,
        "status": a.status,
        "decision_by": a.decision_by,
        "decision_note": a.decision_note,
        "execution_result": a.execution_result_json,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
    }


def _get_tenant_or_404(db: Session, slug: str) -> RestaurantTenant:
    tenant = db.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == slug))
    if tenant is None:
        raise HTTPException(status_code=404, detail=f"Restaurant tenant '{slug}' not found.")
    return tenant


def create_app(database: Database | None = None, settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    db_holder = {"db": database}
    registry = build_default_registry()
    connectors = get_default_connectors()
    runtime = AgentRuntime(settings=cfg, registry=registry, connectors=connectors)
    playbook_runner = InProcessPlaybookRunner(runtime)

    def _db() -> Database:
        if db_holder["db"] is None:
            db_holder["db"] = get_database(cfg)
        return db_holder["db"]

    def _get_optional_principal(request: Request) -> AuthPrincipal | None:
        token = _extract_raw_token(request)
        if not token:
            return None
        with _db().session() as session:
            return resolve_session_token(session, token)

    def require_user(request: Request) -> AuthPrincipal:
        principal = _get_optional_principal(request)
        if principal is None:
            raise HTTPException(status_code=401, detail="請先登入後再瀏覽。")
        return principal

    def require_founder(principal: AuthPrincipal = Depends(require_user)) -> AuthPrincipal:
        if principal.role != "founder":
            raise HTTPException(
                status_code=403,
                detail="僅限創辦人控制台存取，餐廳老闆只可查閱本人餐廳的營運看板。",
            )
        return principal

    def assert_tenant_access(principal: AuthPrincipal, slug: str) -> None:
        if principal.role == "founder":
            return
        if principal.role == "owner" and principal.tenant_slug == slug:
            return
        raise HTTPException(
            status_code=403,
            detail="無權查閱其他餐廳資料，老闆只可操作本人所屬餐廳。",
        )

    def assert_tenant_owner_only(principal: AuthPrincipal, slug: str) -> None:
        if principal.role == "owner" and principal.tenant_slug == slug:
            return
        raise HTTPException(
            status_code=403,
            detail="只有該餐廳的老闆帳號方可批核或駁回營運操作，創辦人控制台僅供只讀巡檢。",
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db_instance = _db()
        with db_instance.session() as session:
            seed_cohort_if_empty(session, cfg)
        yield

    app = FastAPI(
        title="備膳智腦（Mise）— 香港餐飲智能營運中樞",
        version="0.4.0",
        description="專為一人公司服務 10-25 間香港中小型獨立餐廳設計的多租戶智能體框架，支援分店獨立登入與創辦人控制台隔離。",
        lifespan=lifespan,
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _serve_spa():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return {"message": "Mise API is running. Visit /docs for OpenAPI."}
        return FileResponse(index_file)

    @app.get("/sw.js", include_in_schema=False)
    def serve_service_worker():
        sw_file = STATIC_DIR / "sw.js"
        return FileResponse(
            sw_file,
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
        )

    # Separated portal entry routes
    @app.get("/", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    @app.get("/founder", include_in_schema=False)
    @app.get("/founder/login", include_in_schema=False)
    @app.get("/r/{slug}", include_in_schema=False)
    @app.get("/r/{slug}/login", include_in_schema=False)
    def serve_portal(slug: str | None = None):
        return _serve_spa()

    # -----------------------------------------------------------------------
    # Authentication & Portal Metadata Endpoints
    # -----------------------------------------------------------------------

    @app.get("/api/health")
    def health():
        with _db().session() as session:
            tenant_count = session.scalar(select(func.count()).select_from(RestaurantTenant)) or 0
        backend = "postgresql" if cfg.mise_database_url.startswith("postgresql") else "sqlite"
        return {
            "status": "ok",
            "version": "0.3.0",
            "database_backend": backend,
            "resolved_llm_provider": cfg.resolve_provider(),
            "configured_llm_providers": cfg.configured_providers(),
            "llm_models": cfg.model_catalog(),
            "voice_transcription_available": bool(cfg.openai_api_key or cfg.gemini_api_key),
            "tenant_count": tenant_count,
            "prototype_target_cohort": "10-25 restaurants",
        }

    @app.get("/api/auth/me")
    def auth_me(request: Request):
        principal = _get_optional_principal(request)
        if principal is None:
            return {"authenticated": False, "user": None}
        return {"authenticated": True, "user": principal.to_dict()}

    @app.get("/api/auth/portal/{slug}")
    def get_restaurant_login_portal(slug: str):
        """Public branding metadata for a restaurant's dedicated /r/{slug}/login page."""
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            return {
                "slug": tenant.slug,
                "name": tenant.name,
                "concept": tenant.concept,
                "city": tenant.city,
                "login_url": f"/r/{tenant.slug}/login",
            }

    @app.get("/api/auth/demo-directory")
    def get_demo_directory():
        """Prototype helper listing Founder and per-restaurant login links when enabled."""
        if not cfg.mise_show_demo_accounts:
            raise HTTPException(status_code=404, detail="Demo directory disabled.")
        with _db().session() as session:
            tenants = list(
                session.scalars(select(RestaurantTenant).order_by(RestaurantTenant.created_at.asc())).all()
            )
            return {
                "founder": {
                    "login_url": "/founder/login",
                    "email": cfg.mise_founder_email,
                    "password": cfg.mise_founder_password,
                },
                "default_owner_password": cfg.mise_default_owner_password,
                "restaurants": [
                    {
                        "slug": t.slug,
                        "name": t.name,
                        "concept": t.concept,
                        "city": t.city,
                        "owner_name": t.owner_name,
                        "owner_email": t.owner_email,
                        "login_url": f"/r/{t.slug}/login",
                    }
                    for t in tenants
                ],
            }

    @app.post("/api/auth/login")
    def auth_login(payload: LoginRequest, response: Response):
        with _db().session() as session:
            user, result = authenticate_user(
                db=session,
                email=payload.email,
                password=payload.password,
                expected_role=payload.expected_role,
                expected_tenant_slug=payload.expected_tenant_slug,
            )
            if user is None:
                msg = str(result)
                status_code = 403 if any(k in msg for k in ("僅限", "屬於", "跨店", "仅限", "属于")) else 401
                raise HTTPException(status_code=status_code, detail=msg)

            principal = result
            assert isinstance(principal, AuthPrincipal)
            raw_token = create_session(session, user, ttl_hours=cfg.mise_session_ttl_hours)

        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            httponly=True,
            samesite="lax",
            max_age=cfg.mise_session_ttl_hours * 3600,
            path="/",
        )
        redirect_to = "/founder" if principal.role == "founder" else f"/r/{principal.tenant_slug}"
        return {
            "authenticated": True,
            "user": principal.to_dict(),
            "access_token": raw_token,
            "redirect_to": redirect_to,
        }

    @app.post("/api/auth/logout")
    def auth_logout(request: Request, response: Response):
        raw_token = _extract_raw_token(request)
        if raw_token:
            with _db().session() as session:
                revoke_session_token(session, raw_token)
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"authenticated": False, "logged_out": True}

    @app.get("/api/playbooks")
    def list_playbooks(_principal: AuthPrincipal = Depends(require_user)):
        return {
            "playbooks": [
                {
                    "id": pb.id,
                    "name": pb.name,
                    "schedule_cron": pb.schedule_cron,
                    "domain": pb.domain,
                    "description": pb.description,
                }
                for pb in PLAYBOOKS.values()
            ]
        }

    @app.get("/api/tools")
    def list_tools(_principal: AuthPrincipal = Depends(require_user)):
        return {
            "tools": [
                {
                    "name": t.name,
                    "domain": t.domain,
                    "risk_level": t.risk_level,
                    "description": t.description,
                    "parameters": t.parameters,
                }
                for t in registry.all()
            ]
        }

    # -----------------------------------------------------------------------
    # Founder Control Plane (Strictly Founder-Only)
    # -----------------------------------------------------------------------

    @app.get("/api/founder/overview")
    def founder_overview(_founder: AuthPrincipal = Depends(require_founder)):
        with _db().session() as session:
            tenants = list(
                session.scalars(select(RestaurantTenant).order_by(RestaurantTenant.created_at.asc())).all()
            )
            pending_counts = dict(
                session.execute(
                    select(ApprovalRequest.tenant_id, func.count(ApprovalRequest.id))
                    .where(ApprovalRequest.status == "pending")
                    .group_by(ApprovalRequest.tenant_id)
                ).all()
            )
            run_counts = dict(
                session.execute(
                    select(AgentRun.tenant_id, func.count(AgentRun.id)).group_by(AgentRun.tenant_id)
                ).all()
            )

            rows: list[dict[str, Any]] = []
            total_mrr = 0.0
            total_llm_spend = 0.0
            total_pending = 0
            total_runs = 0
            prime_costs: list[float] = []

            for t in tenants:
                pnl = analytics.analyze_daily_sales_and_pnl(session, t, days=7)
                inv = inventory.get_inventory_status(session, t, low_stock_only=True)
                sched = scheduling.get_shift_schedule(session, t, days=7)

                summary = pnl.get("summary") or {}
                prime_pct = float(summary.get("prime_cost_pct", 0.0))
                if prime_pct > 0:
                    prime_costs.append(prime_pct)
                over_target = prime_pct > t.target_prime_cost_pct
                pend = int(pending_counts.get(t.id, 0))
                runs = int(run_counts.get(t.id, 0))

                total_mrr += t.monthly_plan_mrr_usd
                total_llm_spend += t.monthly_llm_spend_usd
                total_pending += pend
                total_runs += runs

                health_status = "attention" if (over_target or sched["open_gaps_count"] > 1) else "healthy"
                if prime_pct > t.target_prime_cost_pct + 3.0:
                    health_status = "critical"

                rows.append(
                    {
                        **_serialize_tenant(t),
                        "health_status": health_status,
                        "weekly_sales_usd": summary.get("gross_sales", 0.0),
                        "prime_cost_pct": prime_pct,
                        "food_cost_pct": summary.get("food_cost_pct", 0.0),
                        "labor_cost_pct": summary.get("labor_cost_pct", 0.0),
                        "below_par_skus": inv["below_reorder_count"],
                        "open_shift_gaps": sched["open_gaps_count"],
                        "pending_approvals": pend,
                        "total_agent_runs": runs,
                    }
                )

            avg_prime = round(sum(prime_costs) / len(prime_costs), 1) if prime_costs else 0.0
            gross_margin_pct = (
                round(((total_mrr - total_llm_spend) / total_mrr) * 100.0, 1) if total_mrr > 0 else 100.0
            )

            return {
                "fleet_summary": {
                    "active_customers": len(tenants),
                    "target_cohort_cap": 25,
                    "monthly_recurring_revenue_usd": round(total_mrr, 2),
                    "monthly_llm_cogs_usd": round(total_llm_spend, 2),
                    "estimated_ai_gross_margin_pct": gross_margin_pct,
                    "total_pending_approvals": total_pending,
                    "total_agent_runs": total_runs,
                    "fleet_avg_prime_cost_pct": avg_prime,
                    "resolved_llm_provider": cfg.resolve_provider(),
                    "database_backend": "postgresql" if cfg.mise_database_url.startswith("postgresql") else "sqlite",
                },
                "tenants": rows,
            }

    @app.post("/api/founder/tenants", status_code=201)
    def create_tenant(payload: TenantCreateRequest, _founder: AuthPrincipal = Depends(require_founder)):
        with _db().session() as session:
            normalized_email = payload.owner_email.strip().lower()
            existing_user = session.scalar(select(UserAccount).where(UserAccount.email == normalized_email))
            if existing_user is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"An account with email '{normalized_email}' already exists.",
                )

            base_slug = _slugify(payload.name)
            slug = base_slug
            suffix = 2
            while session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == slug)):
                slug = f"{base_slug}-{suffix}"
                suffix += 1

            existing_count = session.scalar(select(func.count()).select_from(RestaurantTenant)) or 0
            tenant = RestaurantTenant(
                slug=slug,
                name=payload.name,
                owner_name=payload.owner_name,
                owner_email=normalized_email,
                concept=payload.concept,
                city=payload.city,
                seats=payload.seats,
                pos_provider=payload.pos_provider,
                target_food_cost_pct=payload.target_food_cost_pct,
                target_labor_cost_pct=payload.target_labor_cost_pct,
                target_prime_cost_pct=payload.target_prime_cost_pct,
                autonomy_mode=payload.autonomy_mode,
                auto_approve_po_limit=payload.auto_approve_po_limit,
                monthly_plan_mrr_usd=payload.monthly_plan_mrr_usd,
            )
            session.add(tenant)
            session.flush()

            initial_password = payload.owner_password or cfg.mise_default_owner_password
            ensure_owner_account(session, tenant, initial_password)

            if payload.seed_demo_data:
                provision_tenant_sample_data(
                    db=session,
                    tenant=tenant,
                    seed_index=existing_count + 1,
                    include_pending_approvals=True,
                )

            return {
                "tenant": _serialize_tenant(tenant),
                "owner_login": {
                    "login_url": f"/r/{tenant.slug}/login",
                    "email": normalized_email,
                    "initial_password": initial_password,
                },
            }

    @app.post("/api/founder/fleet-playbook")
    def run_fleet_playbook(payload: FleetPlaybookRequest, _founder: AuthPrincipal = Depends(require_founder)):
        if payload.playbook_id not in PLAYBOOKS:
            raise HTTPException(status_code=400, detail=f"Unknown playbook '{payload.playbook_id}'.")
        results: list[dict[str, Any]] = []
        with _db().session() as session:
            stmt = select(RestaurantTenant).where(RestaurantTenant.status == "active")
            if payload.tenant_slugs:
                stmt = stmt.where(RestaurantTenant.slug.in_(payload.tenant_slugs))
            tenants = list(session.scalars(stmt.order_by(RestaurantTenant.created_at.asc())).all())
            for t in tenants:
                run = playbook_runner.execute(session, t, payload.playbook_id)
                results.append(
                    {
                        "tenant_slug": t.slug,
                        "tenant_name": t.name,
                        "run_id": run.id,
                        "status": run.status,
                        "steps_count": run.steps_count,
                        "approvals_created": run.approvals_created,
                        "estimated_cost_usd": run.estimated_cost_usd,
                    }
                )
        return {
            "playbook_id": payload.playbook_id,
            "tenants_processed": len(results),
            "results": results,
        }

    # -----------------------------------------------------------------------
    # Per-Tenant Restaurant Workspace (Strictly Scoped to Own Owner or Founder)
    # -----------------------------------------------------------------------

    @app.get("/api/tenants/{slug}/workspace")
    def get_tenant_workspace(slug: str, principal: AuthPrincipal = Depends(require_user)):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            inv_status = inventory.get_inventory_status(session, tenant)
            pnl_data = analytics.analyze_daily_sales_and_pnl(session, tenant, days=14)
            menu_data = analytics.analyze_menu_engineering(session, tenant)
            sched_data = scheduling.get_shift_schedule(session, tenant, days=7)
            review_data = guests.get_guest_reviews(session, tenant)
            res_data = guests.get_reservations_overview(session, tenant)

            pos = list(
                session.scalars(
                    select(PurchaseOrder)
                    .where(PurchaseOrder.tenant_id == tenant.id)
                    .order_by(PurchaseOrder.created_at.desc())
                    .limit(10)
                ).all()
            )
            wastes = list(
                session.scalars(
                    select(WasteLog)
                    .where(WasteLog.tenant_id == tenant.id)
                    .order_by(WasteLog.logged_at.desc())
                    .limit(10)
                ).all()
            )
            campaigns = list(
                session.scalars(
                    select(OutreachCampaign)
                    .where(OutreachCampaign.tenant_id == tenant.id)
                    .order_by(OutreachCampaign.created_at.desc())
                    .limit(10)
                ).all()
            )
            approvals = list(
                session.scalars(
                    select(ApprovalRequest)
                    .where(ApprovalRequest.tenant_id == tenant.id)
                    .order_by(ApprovalRequest.created_at.desc())
                    .limit(30)
                ).all()
            )
            runs_total_count = int(
                session.scalar(
                    select(func.count()).select_from(AgentRun).where(AgentRun.tenant_id == tenant.id)
                )
                or 0
            )
            runs = list(
                session.scalars(
                    select(AgentRun)
                    .options(selectinload(AgentRun.steps))
                    .where(AgentRun.tenant_id == tenant.id)
                    .order_by(AgentRun.created_at.desc())
                    .limit(12)
                ).all()
            )
            audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(AuditLog.tenant_id == tenant.id)
                    .order_by(AuditLog.created_at.desc())
                    .limit(25)
                ).all()
            )

            return {
                "tenant": _serialize_tenant(tenant),
                "inventory": inv_status,
                "purchase_orders": [
                    {
                        "id": po.id,
                        "supplier_name": po.supplier_name,
                        "status": po.status,
                        "total_cost": po.total_cost,
                        "expected_delivery_date": po.expected_delivery_date.isoformat()
                        if po.expected_delivery_date
                        else None,
                        "external_reference": po.external_reference,
                        "created_by": po.created_by,
                        "items": po.items_json,
                        "created_at": po.created_at.isoformat() if po.created_at else None,
                    }
                    for po in pos
                ],
                "waste_logs": [
                    {
                        "id": w.id,
                        "item_name": w.item_name,
                        "quantity": w.quantity,
                        "unit": w.unit,
                        "cost_impact": w.cost_impact,
                        "reason": w.reason,
                        "logged_at": w.logged_at.isoformat() if w.logged_at else None,
                    }
                    for w in wastes
                ],
                "sales_pnl": pnl_data,
                "menu_engineering": menu_data,
                "scheduling": sched_data,
                "reviews": review_data,
                "reservations": res_data,
                "campaigns": [
                    {
                        "id": c.id,
                        "title": c.title,
                        "segment": c.segment,
                        "channel": c.channel,
                        "estimated_recipients": c.estimated_recipients,
                        "status": c.status,
                        "created_at": c.created_at.isoformat() if c.created_at else None,
                    }
                    for c in campaigns
                ],
                "approvals": [_serialize_approval(a) for a in approvals],
                "runs": [_serialize_run(r, include_steps=(principal.role == "founder")) for r in runs],
                "runs_total_count": runs_total_count,
                "audit_logs": [
                    {
                        "id": a.id,
                        "actor": a.actor,
                        "action": a.action,
                        "domain": a.domain,
                        "details": a.details_json,
                        "created_at": a.created_at.isoformat() if a.created_at else None,
                    }
                    for a in audits
                ],
            }

    @app.get("/api/tenants/{slug}/runs")
    def list_tenant_runs(
        slug: str,
        limit: int = 100,
        offset: int = 0,
        trigger_type: str | None = None,
        q: str | None = None,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        q_clean = (q or "").strip()[:200]
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            count_stmt = select(func.count()).select_from(AgentRun).where(AgentRun.tenant_id == tenant.id)
            list_stmt = (
                select(AgentRun)
                .options(selectinload(AgentRun.steps))
                .where(AgentRun.tenant_id == tenant.id)
            )
            if trigger_type in ("chat", "playbook"):
                count_stmt = count_stmt.where(AgentRun.trigger_type == trigger_type)
                list_stmt = list_stmt.where(AgentRun.trigger_type == trigger_type)
            if q_clean:
                q_l = q_clean.lower()
                like_pat = f"%{q_clean}%"
                search_clauses = [
                    AgentRun.user_prompt.ilike(like_pat),
                    AgentRun.final_response.ilike(like_pat),
                    AgentRun.playbook_name.ilike(like_pat),
                ]
                matched_pb_ids = [
                    pb.id
                    for pb in PLAYBOOKS.values()
                    if q_l in pb.name.lower() or q_l in pb.description.lower() or q_l in pb.id.lower()
                ]
                if matched_pb_ids:
                    search_clauses.append(AgentRun.playbook_name.in_(matched_pb_ids))
                search_filter = or_(*search_clauses)
                count_stmt = count_stmt.where(search_filter)
                list_stmt = list_stmt.where(search_filter)

            total = int(session.scalar(count_stmt) or 0)
            items = list(
                session.scalars(
                    list_stmt.order_by(AgentRun.created_at.desc()).offset(safe_offset).limit(safe_limit)
                ).all()
            )
            return {
                "total": total,
                "limit": safe_limit,
                "offset": safe_offset,
                "query": q_clean,
                "runs": [_serialize_run(r, include_steps=(principal.role == "founder")) for r in items],
            }

    @app.patch("/api/tenants/{slug}/policy")
    def update_tenant_policy(
        slug: str,
        payload: TenantPolicyUpdateRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            updates = payload.model_dump(exclude_none=True)
            # Only the founder can raise/modify a tenant's monthly LLM budget cap
            if principal.role != "founder" and "monthly_llm_budget_usd" in updates:
                updates.pop("monthly_llm_budget_usd")
            for key, value in updates.items():
                setattr(tenant, key, value)
            actor_label = f"{principal.role}:{principal.full_name}"
            session.add(
                AuditLog(
                    tenant_id=tenant.id,
                    actor=actor_label,
                    action="policy_updated",
                    domain="policy",
                    details_json=updates,
                )
            )
            session.flush()
            return {"tenant": _serialize_tenant(tenant)}

    @app.post("/api/tenants/{slug}/agent/chat")
    def agent_chat(
        slug: str,
        payload: AgentChatRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            run = runtime.run(
                db=session,
                tenant=tenant,
                prompt=payload.prompt,
                trigger_type="chat",
                provider_override=payload.provider_override,
            )
            loaded = session.scalar(
                select(AgentRun).options(selectinload(AgentRun.steps)).where(AgentRun.id == run.id)
            )
            return {"run": _serialize_run(loaded or run, include_steps=(principal.role == "founder"))}

    @app.post("/api/tenants/{slug}/agent/playbook")
    def run_tenant_playbook(
        slug: str,
        payload: PlaybookRunRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        if payload.playbook_id not in PLAYBOOKS:
            raise HTTPException(status_code=400, detail=f"Unknown playbook '{payload.playbook_id}'.")
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            run = playbook_runner.execute(session, tenant, payload.playbook_id)
            loaded = session.scalar(
                select(AgentRun).options(selectinload(AgentRun.steps)).where(AgentRun.id == run.id)
            )
            return {"run": _serialize_run(loaded or run, include_steps=(principal.role == "founder"))}

    @app.post("/api/tenants/{slug}/agent/transcribe")
    def transcribe_agent_voice(
        slug: str,
        payload: VoiceTranscribeRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            tenant_name = tenant.name

        raw_b64 = payload.audio_base64.strip()
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            audio_bytes = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="語音音訊編碼無效，請重新錄音。") from exc

        if not audio_bytes:
            raise HTTPException(status_code=400, detail="錄音內容為空，請再試一次。")
        if len(audio_bytes) > 10 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="錄音檔案過大（上限 10 MB），請縮短語音指令。")

        base_mime = (payload.mime_type or "audio/webm").split(";", 1)[0].strip().lower()
        allowed_mimes = {
            "audio/webm": "webm",
            "audio/mp4": "m4a",
            "audio/m4a": "m4a",
            "audio/x-m4a": "m4a",
            "audio/mpeg": "mp3",
            "audio/ogg": "ogg",
            "audio/wav": "wav",
            "audio/x-wav": "wav",
        }
        ext = allowed_mimes.get(base_mime)
        if not ext:
            raise HTTPException(status_code=400, detail=f"不支援的音訊格式：{base_mime}")

        lang = payload.language or "zh-HK"

        if cfg.openai_api_key:
            transcribe_url = "https://api.openai.com/v1/audio/transcriptions"
            if cfg.openai_base_url and "/chat/completions" in cfg.openai_base_url:
                transcribe_url = cfg.openai_base_url.replace("/chat/completions", "/audio/transcriptions")
            whisper_lang = "en" if lang.startswith("en") else "zh"
            prompt_hint = (
                f"香港餐廳「{tenant_name}」營運語音指令（廣東話繁體中文）：排更、樓面侍應、炒鍋師傅、叫貨採購單、OpenRice、庫存、OT 加班。"
                if whisper_lang == "zh"
                else f"Hong Kong restaurant '{tenant_name}' operations voice command: shift scheduling, inventory purchase orders, prime cost, OpenRice reviews."
            )
            try:
                resp = httpx.post(
                    transcribe_url,
                    headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                    data={
                        "model": "whisper-1",
                        "language": whisper_lang,
                        "prompt": prompt_hint,
                    },
                    files={"file": (f"voice.{ext}", audio_bytes, base_mime)},
                    timeout=35.0,
                )
                resp.raise_for_status()
                body = resp.json()
                transcript = str(body.get("text") or "").strip()
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"語音轉文字服務暫時無法回應：{exc}") from exc
            return {"transcript": transcript, "provider": "openai", "language": lang}

        if cfg.gemini_api_key:
            gemini_mime = "audio/mp4" if base_mime in ("audio/m4a", "audio/x-m4a") else base_mime
            lang_desc = {
                "zh-HK": "香港廣東話繁體中文（保留香港餐飲常用詞如樓面、炒鍋、叫貨、更表、OT）",
                "zh-CN": "中文（繁體中文輸出）",
                "en-US": "English",
            }.get(lang, "香港繁體中文")
            gemini_url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{cfg.gemini_model}:generateContent?key={cfg.gemini_api_key}"
            )
            gemini_payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": (
                                    f"請將這段來自香港餐廳「{tenant_name}」的語音準確逐字轉錄為{lang_desc}。"
                                    "只輸出轉錄文字本身，不要加上任何解釋、引號或標記。"
                                )
                            },
                            {
                                "inlineData": {
                                    "mimeType": gemini_mime,
                                    "data": base64.b64encode(audio_bytes).decode("ascii"),
                                }
                            },
                        ],
                    }
                ],
                "generationConfig": {"temperature": 0.0, "maxOutputTokens": 400},
            }
            try:
                resp = httpx.post(gemini_url, json=gemini_payload, timeout=35.0)
                resp.raise_for_status()
                body = resp.json()
                parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                transcript = "".join(str(p.get("text") or "") for p in parts).strip()
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Gemini 語音轉文字服務暫時無法回應：{exc}") from exc
            return {"transcript": transcript, "provider": "gemini", "language": lang}

        raise HTTPException(
            status_code=501,
            detail="伺服器尚未設定語音轉文字密鑰，請使用瀏覽器內置語音識別或手機鍵盤語音輸入。",
        )

    @app.get("/api/tenants/{slug}/approvals")
    def list_approvals(
        slug: str,
        status: str | None = None,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            stmt = select(ApprovalRequest).where(ApprovalRequest.tenant_id == tenant.id)
            if status:
                stmt = stmt.where(ApprovalRequest.status == status)
            items = list(session.scalars(stmt.order_by(ApprovalRequest.created_at.desc())).all())
            return {"approvals": [_serialize_approval(a) for a in items]}

    @app.post("/api/tenants/{slug}/approvals/{approval_id}/approve")
    def approve_request(
        slug: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                updated = approve_and_execute(
                    db=session,
                    tenant=tenant,
                    registry=registry,
                    connectors=connectors,
                    approval_id=approval_id,
                    decided_by=principal.full_name,
                    note=payload.note,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"approval": _serialize_approval(updated)}

    @app.post("/api/tenants/{slug}/approvals/{approval_id}/reject")
    def reject_request(
        slug: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                updated = reject_approval(
                    db=session,
                    tenant=tenant,
                    approval_id=approval_id,
                    decided_by=principal.full_name,
                    note=payload.note,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"approval": _serialize_approval(updated)}

    @app.post("/api/tenants/{slug}/shifts", status_code=201)
    def create_shift(
        slug: str,
        payload: ShiftCreateRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                created = scheduling.create_shift_assignment(
                    db=session,
                    tenant=tenant,
                    shift_date_str=payload.shift_date,
                    daypart=payload.daypart,
                    role=payload.role,
                    start_time=payload.start_time,
                    end_time=payload.end_time,
                    staff_member_id=payload.staff_member_id,
                    notes=payload.notes,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "shift": created,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    @app.patch("/api/tenants/{slug}/shifts/{shift_id}")
    def update_shift(
        slug: str,
        shift_id: str,
        payload: ShiftUpdateRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                updated = scheduling.reassign_shift_staff(
                    db=session,
                    tenant=tenant,
                    shift_id=shift_id,
                    staff_member_id=payload.staff_member_id,
                    notes=payload.notes,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "shift": updated,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    @app.delete("/api/tenants/{slug}/shifts/{shift_id}")
    def delete_shift(
        slug: str,
        shift_id: str,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                deleted = scheduling.delete_shift_assignment(
                    db=session,
                    tenant=tenant,
                    shift_id=shift_id,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "result": deleted,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    @app.get("/api/tenants/{slug}/staff")
    def list_staff(
        slug: str,
        include_inactive: bool = False,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_access(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            return {
                "staff": scheduling.list_staff_members(
                    db=session,
                    tenant=tenant,
                    include_inactive=include_inactive,
                )
            }

    @app.post("/api/tenants/{slug}/staff", status_code=201)
    def create_staff(
        slug: str,
        payload: StaffCreateRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                member = scheduling.create_staff_member(
                    db=session,
                    tenant=tenant,
                    name=payload.name,
                    role=payload.role,
                    hourly_rate=payload.hourly_rate,
                    max_weekly_hours=payload.max_weekly_hours,
                    phone=payload.phone,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "staff_member": member,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    @app.patch("/api/tenants/{slug}/staff/{staff_id}")
    def update_staff(
        slug: str,
        staff_id: str,
        payload: StaffUpdateRequest,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                member = scheduling.update_staff_member(
                    db=session,
                    tenant=tenant,
                    staff_member_id=staff_id,
                    name=payload.name,
                    role=payload.role,
                    hourly_rate=payload.hourly_rate,
                    max_weekly_hours=payload.max_weekly_hours,
                    phone=payload.phone,
                    active=payload.active,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "staff_member": member,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    @app.delete("/api/tenants/{slug}/staff/{staff_id}")
    def delete_staff(
        slug: str,
        staff_id: str,
        principal: AuthPrincipal = Depends(require_user),
    ):
        assert_tenant_owner_only(principal, slug)
        with _db().session() as session:
            tenant = _get_tenant_or_404(session, slug)
            try:
                result = scheduling.deactivate_staff_member(
                    db=session,
                    tenant=tenant,
                    staff_member_id=staff_id,
                    actor=f"owner:{principal.full_name}",
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "result": result,
                "scheduling": scheduling.get_shift_schedule(session, tenant, days=7),
            }

    return app


app = create_app()
