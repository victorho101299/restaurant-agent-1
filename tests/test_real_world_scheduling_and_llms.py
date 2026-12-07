from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from mise.config import Settings
from mise.db import Database
from mise.domain import scheduling
from mise.harness.llm import AnthropicAdapter, GeminiAdapter, OpenAICompatibleAdapter
from mise.harness.registry import build_default_registry
from mise.harness.runtime import AgentRuntime, build_restaurant_system_prompt
from mise.models import RestaurantTenant


def _login(
    client: TestClient,
    email: str,
    password: str,
    expected_role: str | None = None,
    expected_tenant_slug: str | None = None,
):
    return client.post(
        "/api/auth/login",
        json={
            "email": email,
            "password": password,
            "expected_role": expected_role,
            "expected_tenant_slug": expected_tenant_slug,
        },
    )


def test_real_restaurant_real_employee_crud_and_ai_scheduling(client: TestClient):
    """真實餐廳（seed_demo_data=False）可由老闆管理真實員工（創辦人 403），並以 AI 對話與更表即時排班。"""
    assert _login(client, "founder@beishan.hk", "founder-demo-pass", expected_role="founder").status_code == 200

    # 1) 開通不含演示資料的真實新餐廳
    created = client.post(
        "/api/founder/tenants",
        json={
            "name": "天后真實壽司小店",
            "owner_name": "何家明",
            "owner_email": "ho@tinhausushi.hk",
            "owner_password": "real-owner-pass",
            "concept": "壽司及居酒屋",
            "city": "香港·天后",
            "seats": 38,
            "autonomy_mode": "copilot",
            "seed_demo_data": False,
        },
    )
    assert created.status_code == 201
    slug = created.json()["tenant"]["slug"]

    # 創辦人不可新增或修改真實員工（嚴格只讀 403）
    assert (
        client.post(
            f"/api/tenants/{slug}/staff",
            json={"name": "Alex Wong", "role": "收銀員", "hourly_rate": 78, "max_weekly_hours": 40},
        ).status_code
        == 403
    )

    # 2) 切換為真實餐廳老闆登入
    client.post("/api/auth/logout")
    assert (
        _login(client, "ho@tinhausushi.hk", "real-owner-pass", expected_role="owner", expected_tenant_slug=slug).status_code
        == 200
    )

    ws0 = client.get(f"/api/tenants/{slug}/workspace").json()
    assert ws0["scheduling"]["staff"] == []
    assert ws0["scheduling"]["shifts"] == []

    # 3) 老闆新增 2 名真實員工（英文名 + 自訂崗位「收銀員」、「壽司師傅」）
    st1 = client.post(
        f"/api/tenants/{slug}/staff",
        json={
            "name": "Alex Wong",
            "role": "收銀員",
            "hourly_rate": 78,
            "max_weekly_hours": 40,
            "phone": "+852-9876-5432",
        },
    )
    assert st1.status_code == 201
    alex = st1.json()["staff_member"]
    assert alex["name"] == "Alex Wong"
    assert alex["role"] == "收銀員"

    st2 = client.post(
        f"/api/tenants/{slug}/staff",
        json={
            "name": "林阿傑",
            "role": "壽司師傅",
            "hourly_rate": 110,
            "max_weekly_hours": 44,
            "phone": "+852-9111-2222",
        },
    )
    assert st2.status_code == 201
    kit = st2.json()["staff_member"]

    # 4) 編輯員工資料
    upd = client.patch(
        f"/api/tenants/{slug}/staff/{alex['id']}",
        json={"hourly_rate": 82, "phone": "+852-9876-0001"},
    )
    assert upd.status_code == 200
    assert upd.json()["staff_member"]["hourly_rate"] == 82.0

    # 5) 透過 AI 對話以英文名字（不分大小寫）為真實員工排自訂崗位班次
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排 alex 明日午市做收銀員 11:00-15:00"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] == 0
    assert tomorrow in run["updated_shift_dates"]
    assert "Alex Wong" in run["final_response"]

    ws1 = client.get(f"/api/tenants/{slug}/workspace").json()
    shifts = ws1["scheduling"]["shifts"]
    assert len(shifts) == 1
    assert shifts[0]["staff_name"] == "Alex Wong"
    assert shifts[0]["role"] == "收銀員"
    assert shifts[0]["shift_date"] == tomorrow
    assert shifts[0]["hours"] == 4.0

    alex_after = next(m for m in ws1["scheduling"]["staff"] if m["id"] == alex["id"])
    assert alex_after["hours_scheduled_this_week"] == 4.0

    # 6) 停用員工時，未來班次自動轉為待補空缺且員工移出在職名單
    deact = client.delete(f"/api/tenants/{slug}/staff/{alex['id']}")
    assert deact.status_code == 200
    assert deact.json()["result"]["deactivated"] is True
    assert deact.json()["result"]["unassigned_future_shifts"] == 1
    active_ids = {m["id"] for m in deact.json()["scheduling"]["staff"]}
    assert alex["id"] not in active_ids
    assert kit["id"] in active_ids
    assert deact.json()["scheduling"]["shifts"][0]["status"] == "open_gap"


def test_overtime_guardrail_exposes_inline_override_and_allows_fresh_rerequest(client: TestClient):
    """觸發加班審批護欄時，run 回傳 pending_approvals 供即時授權覆寫，且批核後同日再次申請會建立新待批單。"""
    slug = "wan-chai-bistro"
    assert (
        _login(client, "lin@wanchaibistro.hk", "owner-demo-pass", expected_role="owner", expected_tenant_slug=slug).status_code
        == 200
    )

    # 先排兩更讓周浩然接近上限（31h -> 35h -> 39h）
    for _ in range(2):
        r = client.post(
            f"/api/tenants/{slug}/agent/chat",
            json={"prompt": "幫我安排周浩然明日午市做樓面侍應 11:00-15:00"},
        )
        assert r.status_code == 200
        assert r.json()["run"]["approvals_pending_count"] == 0

    # 第 3 次：39h + 4h = 43h > 40h -> 觸發加班審批護欄，必須回傳 pending_approvals 供前端即時詢問授權覆寫
    ot_run_resp = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排周浩然明日午市做樓面侍應 11:00-15:00"},
    )
    assert ot_run_resp.status_code == 200
    ot_run = ot_run_resp.json()["run"]
    assert ot_run["steps"] == []
    assert ot_run["approvals_created"] == 1
    assert ot_run["approvals_pending_count"] == 1
    assert len(ot_run["pending_approvals"]) == 1
    apr1_id = ot_run["pending_approvals"][0]["id"]
    assert "周浩然" in ot_run["pending_approvals"][0]["title"]
    assert "加班" in ot_run["pending_approvals"][0]["policy_reason"]

    # 老闆一鍵授權覆寫並執行
    apr1_exec = client.post(f"/api/tenants/{slug}/approvals/{apr1_id}/approve", json={"note": "同意加班覆寫"})
    assert apr1_exec.status_code == 200
    assert apr1_exec.json()["approval"]["status"] == "executed"
    assert apr1_exec.json()["approval"]["execution_result"]["staff_name"] == "周浩然"

    # 同日再次申請相同參數：不應誤回傳已執行的舊單，而應建立一張全新待批覆寫單
    ot_run2_resp = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排周浩然明日午市做樓面侍應 11:00-15:00"},
    )
    assert ot_run2_resp.status_code == 200
    ot_run2 = ot_run2_resp.json()["run"]
    assert ot_run2["approvals_created"] == 1
    assert ot_run2["approvals_pending_count"] == 1
    apr2_id = ot_run2["pending_approvals"][0]["id"]
    assert apr2_id != apr1_id


def test_real_llm_adapters_schema_sanitization_and_real_employee_shift_execution(
    test_db: Database, monkeypatch
):
    """驗證真實大模型適配器（Gemini / Anthropic / OpenAI）之 schema 兼容、並行工具分組、多餘參數過濾與真實員工寫庫。"""
    registry = build_default_registry()

    # 1) Gemini schema 絕不可包含 v1beta 拒絕的 default / additionalProperties
    def _assert_no_forbidden_keys(obj: Any):
        if isinstance(obj, dict):
            assert "default" not in obj
            assert "additionalProperties" not in obj
            for v in obj.values():
                _assert_no_forbidden_keys(v)
        elif isinstance(obj, list):
            for it in obj:
                _assert_no_forbidden_keys(it)

    _assert_no_forbidden_keys(registry.gemini_tools())

    # 2) Anthropic 並行 tool_result 必須合併成單一 user 訊息
    captured_anth: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any], status_code: int = 200):
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=httpx.Request("POST", "https://example.com"), response=self)

        def json(self):
            return self._payload

    def _fake_anth_post(self, url, **kwargs):
        captured_anth.append(kwargs["json"])
        return _FakeResp({"content": [{"type": "text", "text": "完成"}], "usage": {"input_tokens": 50, "output_tokens": 20}})

    monkeypatch.setattr(httpx.Client, "post", _fake_anth_post)
    anth = AnthropicAdapter(api_key="test-key", model="claude-3-5-sonnet-latest")
    anth.complete(
        system_prompt="sys",
        messages=[
            {"role": "user", "content": "check"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tu_1", "name": "get_shift_schedule", "arguments": {}},
                    {"id": "tu_2", "name": "get_inventory_status", "arguments": {}},
                ],
            },
            {"role": "tool", "tool_call_id": "tu_1", "tool_name": "get_shift_schedule", "content": {"ok": 1}},
            {"role": "tool", "tool_call_id": "tu_2", "tool_name": "get_inventory_status", "content": {"ok": 2}},
        ],
        registry=registry,
    )
    anth_msgs = captured_anth[-1]["messages"]
    assert len(anth_msgs) == 3  # user, assistant, ONE merged user with 2 tool_result blocks
    assert anth_msgs[2]["role"] == "user"
    assert len(anth_msgs[2]["content"]) == 2

    # 3) Gemini 並行 functionResponse 必須合併成單一 user turn 並保留 thoughtSignature
    captured_gem: list[dict[str, Any]] = []

    def _fake_gem_post(self, url, **kwargs):
        captured_gem.append(kwargs["json"])
        return _FakeResp(
            {
                "candidates": [{"content": {"parts": [{"text": "完成"}]}}],
                "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 15},
            }
        )

    monkeypatch.setattr(httpx.Client, "post", _fake_gem_post)
    gem = GeminiAdapter(api_key="test-key", model="gemini-2.5-flash")
    gem.complete(
        system_prompt="sys",
        messages=[
            {"role": "user", "content": "check"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "g1", "name": "get_shift_schedule", "arguments": {}, "thought_signature": "sig_abc"},
                    {"id": "g2", "name": "get_inventory_status", "arguments": {}},
                ],
            },
            {"role": "tool", "tool_call_id": "g1", "tool_name": "get_shift_schedule", "content": {"ok": 1}},
            {"role": "tool", "tool_call_id": "g2", "tool_name": "get_inventory_status", "content": {"ok": 2}},
        ],
        registry=registry,
    )
    gem_contents = captured_gem[-1]["contents"]
    assert len(gem_contents) == 3
    assert gem_contents[1]["parts"][0]["thoughtSignature"] == "sig_abc"
    assert gem_contents[2]["role"] == "user"
    assert len(gem_contents[2]["parts"]) == 2

    # 4) 端對端真實 OpenAI 工具調用循環：新增真實員工 -> 系統提示包含實時員工與7日日曆 -> 即使大模型多傳未知參數及非標準時間格式仍成功寫入更表
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    with test_db.session() as session:
        tenant = session.scalar(select(RestaurantTenant).where(RestaurantTenant.slug == "wan-chai-bistro"))
        assert tenant is not None
        real_emp = scheduling.create_staff_member(
            db=session,
            tenant=tenant,
            name="Sarah Lam",
            role="侍酒師",
            hourly_rate=95.0,
            max_weekly_hours=40.0,
            phone="+852-9555-8888",
            actor="owner:林婉清",
        )
        sys_prompt = build_restaurant_system_prompt(tenant, db=session)
        assert "Sarah Lam" in sys_prompt
        assert tomorrow in sys_prompt

        turn = {"i": 0}

        def _fake_oai_post(self, url, **kwargs):
            turn["i"] += 1
            if turn["i"] == 1:
                return _FakeResp(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {"name": "get_shift_schedule", "arguments": '{"days": 7}'},
                                        }
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 200, "completion_tokens": 30},
                    }
                )
            if turn["i"] == 2:
                # 故意傳入 staff_name（不傳 ID）、英文 daypart、單數位時間 "9:00" 及未知多餘參數 "reason"
                return _FakeResp(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_2",
                                            "type": "function",
                                            "function": {
                                                "name": "schedule_staff_shift",
                                                "arguments": (
                                                    f'{{"shift_date": "{tomorrow.replace("-", "/")}", '
                                                    f'"daypart": "lunch", "start_time": "9:00", "end_time": "14:00:00", '
                                                    f'"staff_name": "Sarah", "reason": "extra_llm_arg_should_be_ignored"}}'
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 400, "completion_tokens": 50},
                    }
                )
            return _FakeResp(
                {
                    "choices": [{"message": {"content": "已安排 Sarah Lam 明日午市擔任侍酒師（09:00-14:00）。"}}],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 40},
                }
            )

        monkeypatch.setattr(httpx.Client, "post", _fake_oai_post)
        runtime = AgentRuntime(
            settings=Settings(
                mise_llm_provider="openai",
                openai_api_key="sk-test-real",
                openai_model="gpt-4o-mini",
            )
        )
        run = runtime.run(session, tenant, "Arrange Sarah for tomorrow lunch 9:00-14:00", provider_override="openai")
        assert run.status == "completed"
        assert run.provider_used == "openai"
        assert run.model_used == "gpt-4o-mini"

        sched = scheduling.get_shift_schedule(session, tenant, days=7)
        sarah_shifts = [s for s in sched["shifts"] if s["staff_member_id"] == real_emp["id"]]
        assert len(sarah_shifts) == 1
        assert sarah_shifts[0]["shift_date"] == tomorrow
        assert sarah_shifts[0]["daypart"] == "午市"
        assert sarah_shifts[0]["role"] == "侍酒師"
        assert sarah_shifts[0]["start_time"] == "09:00"
        assert sarah_shifts[0]["end_time"] == "14:00"
        assert sarah_shifts[0]["hours"] == 5.0

        # 5) 驗證大模型 API 回傳 HTTP 401 時優雅降級為 status="failed" 而非崩潰 500
        def _fake_401_post(self, url, **kwargs):
            return _FakeResp({"error": "invalid_api_key"}, status_code=401)

        monkeypatch.setattr(httpx.Client, "post", _fake_401_post)
        failed_run = runtime.run(session, tenant, "test bad key", provider_override="openai")
        assert failed_run.status == "failed"
        assert "HTTP 401" in failed_run.final_response
