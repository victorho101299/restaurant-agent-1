from __future__ import annotations

from sqlalchemy import select

from mise.config import Settings
from mise.db import Database
from mise.harness.playbooks import PLAYBOOKS, InProcessPlaybookRunner
from mise.harness.runtime import AgentRuntime
from mise.models import RestaurantTenant


def test_all_four_playbooks_execute_multistep_loops(test_db: Database):
    """四大香港餐飲定時劇本均能完成多步真實工具調用並輸出繁體簡報。"""
    runtime = AgentRuntime(settings=Settings(mise_llm_provider="demo"))
    runner = InProcessPlaybookRunner(runtime)

    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "sha-tin-roast"))
        assert tenant is not None

        for pb_id in PLAYBOOKS:
            run = runner.execute(session, tenant, pb_id)
            assert run.status == "completed"
            assert run.steps_count >= 2
            assert run.final_response.strip() != ""
            assert run.provider_used == "demo"
            assert run.estimated_cost_usd > 0


def test_outreach_campaign_always_requires_approval(test_db: Database):
    """即使餐廳處於限額託管模式，WhatsApp 熟客批量推廣仍必須送審攔截。"""
    runtime = AgentRuntime(settings=Settings(mise_llm_provider="demo"))
    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "mk-cha-chaan-teng"))
        assert tenant is not None
        assert tenant.autonomy_mode == "autopilot_bounded"

        run = runtime.run(session, tenant, "請針對近30日未回訪 VIP 熟客發起一次 WhatsApp 優惠推廣。")
        assert run.status == "completed"
        assert run.approvals_created >= 1
        assert "已送入待批核" in run.final_response
