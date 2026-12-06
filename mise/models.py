from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from mise.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class RestaurantTenant(Base):
    """Represents one independent restaurant customer in the 10-25 customer cohort."""

    __tablename__ = "restaurant_tenants"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rest"))
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_name: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_email: Mapped[str] = mapped_column(String(160), nullable=False)
    concept: Mapped[str] = mapped_column(String(80), nullable=False)  # 例：「現代粵菜」
    city: Mapped[str] = mapped_column(String(80), default="香港·灣仔")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Hong_Kong")
    seats: Mapped[int] = mapped_column(Integer, default=58)
    pos_provider: Mapped[str] = mapped_column(String(40), default="eats365_mock")

    # 財務與核心成本紅線（香港餐飲高人工結構）
    target_food_cost_pct: Mapped[float] = mapped_column(Float, default=30.0)
    target_labor_cost_pct: Mapped[float] = mapped_column(Float, default=28.0)
    target_prime_cost_pct: Mapped[float] = mapped_column(Float, default=58.0)

    # 自主等級與人工審批護欄
    autonomy_mode: Mapped[str] = mapped_column(String(32), default="copilot")
    auto_approve_po_limit: Mapped[float] = mapped_column(Float, default=2000.0)  # 港幣 HK$
    require_approval_for_guest_comms: Mapped[bool] = mapped_column(Boolean, default=True)
    require_approval_for_overtime: Mapped[bool] = mapped_column(Boolean, default=True)

    # 模型路由與單店月度算力預算（港幣 HK$）
    llm_provider: Mapped[str] = mapped_column(String(32), default="auto")
    monthly_llm_budget_usd: Mapped[float] = mapped_column(Float, default=220.0)
    monthly_llm_spend_usd: Mapped[float] = mapped_column(Float, default=0.0)
    monthly_plan_mrr_usd: Mapped[float] = mapped_column(Float, default=1980.0)

    status: Mapped[str] = mapped_column(String(24), default="active")  # active | onboarding | paused
    api_key: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: new_id("mk"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Domain 1: Inventory, Par Levels, Waste & Supplier Purchase Orders
# ---------------------------------------------------------------------------


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sku", name="uq_inventory_tenant_sku"),
        Index("ix_inventory_tenant_cat", "tenant_id", "category"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("inv"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(48), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False)  # protein, produce, dairy, dry, beverage
    unit: Mapped[str] = mapped_column(String(24), nullable=False)  # lb, kg, case, bottle, ea
    on_hand: Mapped[float] = mapped_column(Float, nullable=False)
    par_level: Mapped[float] = mapped_column(Float, nullable=False)
    reorder_point: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost: Mapped[float] = mapped_column(Float, nullable=False)
    supplier_name: Mapped[str] = mapped_column(String(120), nullable=False)
    lead_time_days: Mapped[int] = mapped_column(Integer, default=2)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (Index("ix_po_tenant_status", "tenant_id", "status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("po"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    supplier_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="submitted")  # submitted | delivered | cancelled
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    total_cost: Mapped[float] = mapped_column(Float, default=0.0)
    expected_delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    external_reference: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), default="agent")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WasteLog(Base):
    __tablename__ = "waste_logs"
    __table_args__ = (Index("ix_waste_tenant_date", "tenant_id", "logged_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("wst"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    inventory_item_id: Mapped[str] = mapped_column(String(40), ForeignKey("inventory_items.id", ondelete="CASCADE"))
    item_name: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(24), nullable=False)
    cost_impact: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(120), nullable=False)  # spoilage, over_prep, dropped, quality
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Domain 2: Daily POS Sales, Prime-Cost P&L & Menu Engineering
# ---------------------------------------------------------------------------


class DailySalesMetric(Base):
    __tablename__ = "daily_sales_metrics"
    __table_args__ = (UniqueConstraint("tenant_id", "business_date", name="uq_sales_tenant_date"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("sal"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    business_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    gross_sales: Mapped[float] = mapped_column(Float, nullable=False)
    food_sales: Mapped[float] = mapped_column(Float, nullable=False)
    beverage_sales: Mapped[float] = mapped_column(Float, nullable=False)
    covers: Mapped[int] = mapped_column(Integer, nullable=False)
    food_cost: Mapped[float] = mapped_column(Float, nullable=False)
    labor_cost: Mapped[float] = mapped_column(Float, nullable=False)
    comps_and_voids: Mapped[float] = mapped_column(Float, default=0.0)
    weather_note: Mapped[str] = mapped_column(String(80), default="Clear")


class MenuItem(Base):
    __tablename__ = "menu_items"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_menu_tenant_name"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("mnu"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False)  # Entree, Starter, Dessert, Beverage
    price: Mapped[float] = mapped_column(Float, nullable=False)
    recipe_cost: Mapped[float] = mapped_column(Float, nullable=False)
    weekly_units_sold: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ---------------------------------------------------------------------------
# Domain 3: Staff Scheduling, Labor Cost & Shift Coverage
# ---------------------------------------------------------------------------


class StaffMember(Base):
    __tablename__ = "staff_members"
    __table_args__ = (Index("ix_staff_tenant_role", "tenant_id", "role"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("stf"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(48), nullable=False)  # Line Cook, Sous Chef, Server, Bartender, Host
    hourly_rate: Mapped[float] = mapped_column(Float, nullable=False)
    max_weekly_hours: Mapped[float] = mapped_column(Float, default=40.0)
    hours_scheduled_this_week: Mapped[float] = mapped_column(Float, default=0.0)
    phone: Mapped[str] = mapped_column(String(32), default="+1-555-0100")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ShiftAssignment(Base):
    __tablename__ = "shift_assignments"
    __table_args__ = (Index("ix_shift_tenant_date", "tenant_id", "shift_date"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("shf"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    shift_date: Mapped[date] = mapped_column(Date, nullable=False)
    daypart: Mapped[str] = mapped_column(String(24), default="Dinner")  # Prep | Lunch | Dinner
    role: Mapped[str] = mapped_column(String(48), nullable=False)
    start_time: Mapped[str] = mapped_column(String(16), nullable=False)
    end_time: Mapped[str] = mapped_column(String(16), nullable=False)
    hours: Mapped[float] = mapped_column(Float, nullable=False)
    staff_member_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("staff_members.id", ondelete="SET NULL"), nullable=True
    )
    staff_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="scheduled")  # scheduled | open_gap | callout | covered
    notes: Mapped[str] = mapped_column(Text, default="")


# ---------------------------------------------------------------------------
# Domain 4: Guest Reviews, Reservations & Customer Outreach
# ---------------------------------------------------------------------------


class GuestReview(Base):
    __tablename__ = "guest_reviews"
    __table_args__ = (Index("ix_review_tenant_status", "tenant_id", "reply_status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rev"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(32), nullable=False)  # Google, Yelp, OpenTable
    author_name: Mapped[str] = mapped_column(String(120), nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-5
    comment: Mapped[str] = mapped_column(Text, nullable=False)
    sentiment: Mapped[str] = mapped_column(String(24), default="neutral")  # positive | mixed | negative
    reply_status: Mapped[str] = mapped_column(String(24), default="unanswered")  # unanswered | pending | published
    reply_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (Index("ix_res_tenant_date", "tenant_id", "reservation_date"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rsv"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    reservation_date: Mapped[date] = mapped_column(Date, nullable=False)
    slot_time: Mapped[str] = mapped_column(String(16), nullable=False)
    guest_name: Mapped[str] = mapped_column(String(120), nullable=False)
    party_size: Mapped[int] = mapped_column(Integer, nullable=False)
    vip_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    dietary_notes: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(24), default="confirmed")  # confirmed | seated | cancelled


class OutreachCampaign(Base):
    __tablename__ = "outreach_campaigns"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("cmp"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(140), nullable=False)
    segment: Mapped[str] = mapped_column(String(80), nullable=False)  # e.g. "lapsed_vips_30d"
    channel: Mapped[str] = mapped_column(String(24), default="email")  # email | sms
    message_body: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_recipients: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="sent")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Agent Harness Core: Runs, Step Traces, HITL Approvals & Immutable Audit Log
# ---------------------------------------------------------------------------


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_run_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("run"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    trigger_type: Mapped[str] = mapped_column(String(32), default="chat")  # chat | playbook | webhook
    playbook_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    final_response: Mapped[str] = mapped_column(Text, default="")
    provider_used: Mapped[str] = mapped_column(String(32), default="demo")
    model_used: Mapped[str] = mapped_column(String(64), default="mise-demo-sim-v1")
    status: Mapped[str] = mapped_column(String(24), default="completed")  # running | completed | blocked_budget | failed
    steps_count: Mapped[int] = mapped_column(Integer, default=0)
    approvals_created: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    steps: Mapped[list["AgentStep"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="AgentStep.step_index"
    )


class AgentStep(Base):
    __tablename__ = "agent_steps"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("stp"))
    run_id: Mapped[str] = mapped_column(String(40), ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(40), index=True)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(String(24), nullable=False)  # tool_call | response | guardrail
    tool_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tool_domain: Mapped[str | None] = mapped_column(String(32), nullable=True)
    policy_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)  # allow | require_approval | deny
    arguments_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    run: Mapped[AgentRun] = relationship(back_populates="steps")


class ApprovalRequest(Base):
    """Human-in-the-loop gate for high-impact restaurant actions."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        Index("ix_approval_tenant_status", "tenant_id", "status"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_approval_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("apr"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(24), default="high_impact")
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    policy_reason: Mapped[str] = mapped_column(String(240), nullable=False)
    estimated_dollar_impact: Mapped[float] = mapped_column(Float, default=0.0)
    arguments_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending")  # pending | approved | rejected | executed
    decision_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    """Immutable audit log of every state-changing action across all tenants."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("aud"))
    tenant_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), index=True
    )
    actor: Mapped[str] = mapped_column(String(120), nullable=False)  # agent | owner:<name> | founder
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Authentication & Role-Based Tenant Access (Founder vs Individual Owners)
# ---------------------------------------------------------------------------


class UserAccount(Base):
    """Represents either the solo founder or a specific restaurant owner bound to one tenant."""

    __tablename__ = "user_accounts"
    __table_args__ = (Index("ix_user_role_tenant", "role", "tenant_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(160), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)  # founder | owner
    tenant_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("restaurant_tenants.id", ondelete="CASCADE"), nullable=True, index=True
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    """Server-side revocable session tokens stored as SHA-256 digests."""

    __tablename__ = "user_sessions"
    __table_args__ = (Index("ix_session_user", "user_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ses"))
    user_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

