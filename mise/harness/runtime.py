from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any

import httpx
from sqlalchemy.orm import Session

from mise.config import Settings, get_settings
from mise.connectors.interfaces import ConnectorBundle, get_default_connectors
from mise.domain.scheduling import WEEKDAY_ZH, list_staff_members
from mise.harness.llm import build_llm_adapter
from mise.harness.policy import PolicyEngine, create_or_reuse_approval
from mise.harness.registry import ToolRegistry, build_default_registry
from mise.models import AgentRun, AgentStep, RestaurantTenant


def build_restaurant_system_prompt(tenant: RestaurantTenant, db: Session | None = None) -> str:
    today = date.today()
    weekday_zh = WEEKDAY_ZH[today.weekday()]
    day_aliases = {0: "今日", 1: "明日", 2: "後日"}
    cal_lines = []
    for i in range(7):
        d = today + timedelta(days=i)
        alias = f"{day_aliases[i]} " if i in day_aliases else ""
        cal_lines.append(f"  - {alias}{d.isoformat()}（{WEEKDAY_ZH[d.weekday()]}）")
    calendar_block = "\n".join(cal_lines)

    staff_block = ""
    if db is not None:
        staff_list = list_staff_members(db, tenant, include_inactive=False)
        if staff_list:
            staff_lines = [
                f"  - {m['name']}｜崗位：{m['role']}｜ID：`{m['id']}`｜時薪 HK${m['hourly_rate']:.0f}｜本週已排 {m['hours_scheduled_this_week']}/{m['max_weekly_hours']}h"
                for m in staff_list[:40]
            ]
            staff_block = "本餐廳現職實時員工名單：\n" + "\n".join(staff_lines) + "\n\n"
        else:
            staff_block = (
                "本餐廳現職實時員工名單：（目前尚未登記任何員工；如老闆提供新員工資料，可調用 add_staff_member 建立，或提醒老闆於「更表與人工成本」新增員工）。\n\n"
            )

    return (
        f"你是「備膳智腦（Mise）」，專為香港獨立餐飲商戶打造的營運智能體副駕駛，現正服務餐廳「{tenant.name}」"
        f"（菜系：{tenant.concept}，{tenant.seats} 座，{tenant.city}，老闆：{tenant.owner_name}）。\n"
        f"今日日期：{today.isoformat()}（{weekday_zh}）。\n"
        f"未來 7 日日期對照表（排班請嚴格採用下列 ISO 日期 YYYY-MM-DD）：\n"
        f"{calendar_block}\n\n"
        f"{staff_block}"
        f"餐廳營運紅線：\n"
        f"- 目標食材成本率：{tenant.target_food_cost_pct}%\n"
        f"- 目標人工成本率：{tenant.target_labor_cost_pct}%\n"
        f"- 目標核心成本率（食材+人工）：<= {tenant.target_prime_cost_pct}%\n"
        f"現行安全與審批護欄：\n"
        f"- 自主模式：{tenant.autonomy_mode}\n"
        f"- 採購單免批額度：HK${tenant.auto_approve_po_limit:,.2f}\n"
        f"- 食評回覆須批核：{tenant.require_approval_for_guest_comms}\n"
        f"- 加班補位須批核：{tenant.require_approval_for_overtime}\n\n"
        "工作準則：\n"
        "1. 嚴禁憑空推算數據，回應或建議前必須先調用工具查閱餐廳實時 POS、庫存、更表及食評資料。\n"
        "2. 嚴格遵守人工審批機制：若工具返回 status='pending_approval'，必須清楚告知老闆該項目已送入審批隊列等待批核，切勿聲稱已發單、已排班或已發佈。\n"
        "3. 真實對話式排班：老闆可直接以廣東話、繁體／簡體中文或英文新增、調更、補位、取消班次或新增員工：\n"
        "   - 修改更表前請先調用 get_shift_schedule 查閱未來 7 日現有班次（取得真實 shift_id）及員工最新工時；\n"
        "   - 新增班次（例如「安排某某明日午市做樓面」）請調用 schedule_staff_shift，並優先傳入真實 staff_member_id 或 staff_name、ISO 日期（YYYY-MM-DD）、daypart（午市/晚市/全日）、start_time/end_time（HH:MM）及崗位 role；\n"
        "   - 調更、換人或將現有班次改由指定員工當值（例如「將明日晚市樓面改由某某當值」）請調用 reassign_staff_shift（若該時段尚無班次，改用 schedule_staff_shift 新增）；\n"
        "   - 為請假／空缺班次安排補位請調用 assign_shift_coverage；取消／刪除班次請調用 remove_staff_shift；\n"
        "   - 若老闆要求登記新入職員工，請調用 add_staff_member。\n"
        "4. 以資深香港餐飲營運經理兼財務顧問的口吻，簡潔務實輸出繁體中文簡報，重點關注核心成本率、鮮貨報損、人手編更、OpenRice/Google 口碑及熟客回頭率。"
    )


class AgentRuntime:
    """Bounded multi-step agent loop with tenant budget caps, policy gating, and full step tracing."""

    def __init__(
        self,
        settings: Settings | None = None,
        registry: ToolRegistry | None = None,
        policy_engine: PolicyEngine | None = None,
        connectors: ConnectorBundle | None = None,
    ):
        self.settings = settings or get_settings()
        self.registry = registry or build_default_registry()
        self.policy = policy_engine or PolicyEngine()
        self.connectors = connectors or get_default_connectors()

    def run(
        self,
        db: Session,
        tenant: RestaurantTenant,
        prompt: str,
        trigger_type: str = "chat",
        playbook_name: str | None = None,
        provider_override: str | None = None,
    ) -> AgentRun:
        started = time.perf_counter()
        requested_provider = provider_override or tenant.llm_provider
        adapter = build_llm_adapter(self.settings, requested_provider)

        run_record = AgentRun(
            tenant_id=tenant.id,
            trigger_type=trigger_type,
            playbook_name=playbook_name,
            user_prompt=prompt,
            provider_used=adapter.provider_name,
            model_used=adapter.model_name,
            status="running",
        )
        db.add(run_record)
        db.flush()

        # 單店月度 AI 算力預算護欄（保障一人公司 SaaS 毛利率）
        if tenant.monthly_llm_spend_usd >= tenant.monthly_llm_budget_usd:
            run_record.status = "blocked_budget"
            run_record.final_response = (
                f"餐廳「{tenant.name}」本月 AI 算力預算（HK${tenant.monthly_llm_budget_usd:.2f}）已用盡。"
                f"請聯絡創辦人控制台調高額度後再繼續使用。"
            )
            db.add(
                AgentStep(
                    run_id=run_record.id,
                    tenant_id=tenant.id,
                    step_index=1,
                    step_type="guardrail",
                    policy_decision="deny",
                    result_json={
                        "reason": "monthly_llm_budget_exceeded",
                        "spend": tenant.monthly_llm_spend_usd,
                        "budget": tenant.monthly_llm_budget_usd,
                    },
                )
            )
            run_record.steps_count = 1
            run_record.latency_ms = int((time.perf_counter() - started) * 1000)
            db.flush()
            return run_record

        system_prompt = build_restaurant_system_prompt(tenant, db=db)
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]

        step_index = 0
        total_in = 0
        total_out = 0
        total_cost = 0.0
        approvals_created = 0
        final_text = ""
        run_status = "completed"

        for _turn in range(self.settings.mise_max_agent_steps):
            try:
                llm_resp = adapter.complete(system_prompt=system_prompt, messages=messages, registry=self.registry)
            except Exception as exc:
                run_status = "failed"
                step_index += 1
                err_detail = str(exc)
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                    err_detail = f"HTTP {exc.response.status_code}: {exc.response.text[:300]}"
                db.add(
                    AgentStep(
                        run_id=run_record.id,
                        tenant_id=tenant.id,
                        step_index=step_index,
                        step_type="guardrail",
                        policy_decision="error",
                        result_json={
                            "provider": adapter.provider_name,
                            "model": adapter.model_name,
                            "error": err_detail,
                        },
                    )
                )
                final_text = (
                    f"大模型引擎（{adapter.provider_name} / {adapter.model_name}）調用失敗：{err_detail}\n\n"
                    f"請檢查伺服器環境變數中的 API 密鑰、模型名稱或網絡連線；如欲即時測試流程，亦可於「風控護欄與審計」切換引擎路由。"
                )
                break

            total_in += llm_resp.input_tokens
            total_out += llm_resp.output_tokens
            total_cost += llm_resp.estimated_cost_usd

            if not llm_resp.tool_calls:
                final_text = llm_resp.content
                step_index += 1
                db.add(
                    AgentStep(
                        run_id=run_record.id,
                        tenant_id=tenant.id,
                        step_index=step_index,
                        step_type="response",
                        result_json={"preview": final_text[:300]},
                    )
                )
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": llm_resp.content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                            **({"thought_signature": tc.thought_signature} if tc.thought_signature else {}),
                        }
                        for tc in llm_resp.tool_calls
                    ],
                }
            )

            for tc in llm_resp.tool_calls:
                step_index += 1
                t_start = time.perf_counter()
                spec = self.registry.get(tc.name)
                safe_args: dict[str, Any] = tc.arguments if isinstance(tc.arguments, dict) else {}
                if spec is None:
                    result_payload: dict[str, Any] = {"error": f"Unknown tool '{tc.name}'."}
                    decision_label = "deny"
                    domain_label = "unknown"
                else:
                    domain_label = spec.domain
                    safe_args = spec.sanitize_arguments(tc.arguments)
                    try:
                        decision = self.policy.evaluate(
                            db=db,
                            tenant=tenant,
                            tool_name=spec.name,
                            risk_level=spec.risk_level,
                            args=safe_args,
                        )
                        decision_label = decision.decision
                        if decision.decision == "deny":
                            result_payload = {"status": "denied", "reason": decision.reason}
                        elif decision.decision == "require_approval":
                            approval, created = create_or_reuse_approval(
                                db=db,
                                tenant=tenant,
                                run_id=run_record.id,
                                tool_name=spec.name,
                                domain=spec.domain,
                                risk_level=spec.risk_level,
                                decision=decision,
                                args=safe_args,
                            )
                            if created:
                                approvals_created += 1
                            result_payload = {
                                "status": "pending_approval",
                                "approval_id": approval.id,
                                "title": approval.title,
                                "policy_reason": approval.policy_reason,
                                "estimated_dollar_impact": approval.estimated_dollar_impact,
                                "already_queued_today": not created,
                            }
                        else:
                            result_payload = spec.handler(
                                db=db,
                                tenant=tenant,
                                connectors=self.connectors,
                                actor="agent",
                                **safe_args,
                            )
                    except Exception as exc:
                        decision_label = "error"
                        result_payload = {"error": str(exc)}

                dur_ms = int((time.perf_counter() - t_start) * 1000)
                db.add(
                    AgentStep(
                        run_id=run_record.id,
                        tenant_id=tenant.id,
                        step_index=step_index,
                        step_type="tool_call",
                        tool_name=tc.name,
                        tool_domain=domain_label,
                        policy_decision=decision_label,
                        arguments_json=safe_args,
                        result_json=result_payload,
                        duration_ms=dur_ms,
                    )
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "content": result_payload,
                    }
                )
        else:
            final_text = (
                final_text
                or "已達單輪最大推理步數，請查閱已執行動作及「待老闆批核」隊列。"
            )

        run_record.final_response = final_text
        run_record.status = run_status
        run_record.steps_count = step_index
        run_record.approvals_created = approvals_created
        run_record.input_tokens = total_in
        run_record.output_tokens = total_out
        run_record.estimated_cost_usd = round(total_cost, 6)
        run_record.latency_ms = int((time.perf_counter() - started) * 1000)

        tenant.monthly_llm_spend_usd = round(tenant.monthly_llm_spend_usd + total_cost, 6)
        db.flush()
        return run_record
