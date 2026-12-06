from __future__ import annotations

import pytest
from sqlalchemy import func, select

from mise.config import Settings
from mise.connectors.interfaces import get_default_connectors
from mise.db import Database
from mise.harness.policy import PolicyEngine, approve_and_execute, create_or_reuse_approval
from mise.harness.registry import build_default_registry
from mise.harness.runtime import AgentRuntime
from mise.models import ApprovalRequest, PurchaseOrder, RestaurantTenant, ShiftAssignment, StaffMember


def test_cross_tenant_approval_isolation(test_db: Database):
    """餐廳 B 老闆絕不可越權批核或執行餐廳 A 的審批單。"""
    registry = build_default_registry()
    connectors = get_default_connectors()

    with test_db.session() as session:
        tenant_a = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "wan-chai-bistro"))
        tenant_b = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "tst-hotpot"))
        assert tenant_a and tenant_b

        approval_a = session.scalar(
            select(ApprovalRequest).where(
                ApprovalRequest.tenant_id == tenant_a.id,
                ApprovalRequest.status == "pending",
            )
        )
        assert approval_a is not None

        with pytest.raises(ValueError, match="not found for tenant"):
            approve_and_execute(
                db=session,
                tenant=tenant_b,
                registry=registry,
                connectors=connectors,
                approval_id=approval_a.id,
                decided_by="跨店越權者",
            )


def test_po_threshold_and_idempotent_approval_execution(test_db: Database):
    """超過免批額度（HK$1,200）的採購單送入審批隊列，且重複點擊批准嚴格冪等僅下一單。"""
    policy = PolicyEngine()
    registry = build_default_registry()
    connectors = get_default_connectors()

    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "tst-hotpot"))
        assert tenant is not None
        tenant.autonomy_mode = "copilot"
        tenant.auto_approve_po_limit = 1200.0

        # 小額採購（< HK$1,200）自動放行
        small_args = {"supplier_name": "油麻地果欄鮮蔬直供", "items": [{"sku": "PRD-201", "quantity": 4}]}
        d_small = policy.evaluate(session, tenant, "create_supplier_purchase_order", "high_impact", small_args)
        assert d_small.decision == "allow"

        # 大額採購（> HK$1,200）送審攔截
        big_args = {"supplier_name": "香港仔活海鮮批發", "items": [{"sku": "PRO-102", "quantity": 18}]}
        d_big = policy.evaluate(session, tenant, "create_supplier_purchase_order", "high_impact", big_args)
        assert d_big.decision == "require_approval"
        assert d_big.estimated_dollar_impact > 1200.0

        req1, created1 = create_or_reuse_approval(
            session, tenant, None, "create_supplier_purchase_order", "inventory", "high_impact", d_big, big_args
        )
        req2, created2 = create_or_reuse_approval(
            session, tenant, None, "create_supplier_purchase_order", "inventory", "high_impact", d_big, big_args
        )
        assert created1 is True
        assert created2 is False
        assert req1.id == req2.id

        po_before = session.scalar(
            select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id)
        )
        res_first = approve_and_execute(session, tenant, registry, connectors, req1.id, "陳志遠")
        res_second = approve_and_execute(session, tenant, registry, connectors, req1.id, "陳志遠")
        po_after = session.scalar(
            select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id)
        )

        assert res_first.status == "executed"
        assert res_second.status == "executed"
        assert po_after == po_before + 1


def test_overtime_shift_coverage_gating(test_db: Database):
    """安排即將超出 40h 週工時的炒鍋師傅補位，必須觸發 OT 加班護欄進入審批隊列。"""
    policy = PolicyEngine()
    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "wan-chai-bistro"))
        assert tenant is not None
        callout_shift = session.scalar(
            select(ShiftAssignment).where(
                ShiftAssignment.tenant_id == tenant.id,
                ShiftAssignment.status == "callout",
            )
        )
        wong = session.scalar(
            select(StaffMember).where(
                StaffMember.tenant_id == tenant.id,
                StaffMember.name == "王偉文",
            )
        )
        assert callout_shift and wong  # 王偉文已編 37.5h + 6.5h = 44h -> 4h OT

        dec = policy.evaluate(
            session,
            tenant,
            "assign_shift_coverage",
            "high_impact",
            {"shift_id": callout_shift.id, "staff_member_id": wong.id},
        )
        assert dec.decision == "require_approval"
        assert "加班" in dec.reason


def test_monthly_llm_budget_guardrail(test_db: Database):
    """當餐廳月度 AI 算力費用達到預算上限時，運行引擎自動攔截。"""
    runtime = AgentRuntime(settings=Settings(mise_llm_provider="demo"))
    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "mk-cha-chaan-teng"))
        assert tenant is not None
        tenant.monthly_llm_budget_usd = 60.0
        tenant.monthly_llm_spend_usd = 60.5

        run = runtime.run(session, tenant, "請盤點現有庫存")
        assert run.status == "blocked_budget"
        assert "預算" in run.final_response
