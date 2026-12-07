from __future__ import annotations

from fastapi.testclient import TestClient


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


def test_unauthenticated_endpoints_require_login(client: TestClient):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False
    assert client.get("/api/founder/overview").status_code == 401
    assert client.get("/api/tenants/wan-chai-bistro/workspace").status_code == 401
    assert client.post("/api/tenants/wan-chai-bistro/agent/chat", json={"prompt": "查營業額"}).status_code == 401


def test_owner_login_strict_isolation_and_no_founder_access(client: TestClient):
    portal = client.get("/api/auth/portal/wan-chai-bistro")
    assert portal.status_code == 200
    assert portal.json()["name"] == "灣仔小館 · 現代粵菜"

    # 老闆不能從創辦人入口登入
    bad_founder = _login(client, "lin@wanchaibistro.hk", "owner-demo-pass", expected_role="founder")
    assert bad_founder.status_code == 403

    # 灣仔小館老闆不能從尖沙咀老火湯鍋專屬登入頁登入
    bad_other_portal = _login(
        client,
        "lin@wanchaibistro.hk",
        "owner-demo-pass",
        expected_role="owner",
        expected_tenant_slug="tst-hotpot",
    )
    assert bad_other_portal.status_code == 403

    # 正常登入灣仔小館專屬入口
    ok = _login(
        client,
        "lin@wanchaibistro.hk",
        "owner-demo-pass",
        expected_role="owner",
        expected_tenant_slug="wan-chai-bistro",
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["role"] == "owner"
    assert ok.json()["user"]["tenant_slug"] == "wan-chai-bistro"
    assert ok.json()["redirect_to"] == "/r/wan-chai-bistro"

    # 可查閱本人餐廳
    own = client.get("/api/tenants/wan-chai-bistro/workspace")
    assert own.status_code == 200
    assert own.json()["tenant"]["slug"] == "wan-chai-bistro"

    # 嚴禁跨店查閱其他餐廳
    assert client.get("/api/tenants/tst-hotpot/workspace").status_code == 403
    assert client.post("/api/tenants/tst-hotpot/agent/chat", json={"prompt": "睇生意額"}).status_code == 403
    assert client.get("/api/tenants/tst-hotpot/approvals").status_code == 403

    # 嚴禁存取創辦人控制台介面
    assert client.get("/api/founder/overview").status_code == 403
    assert client.post("/api/founder/fleet-playbook", json={"playbook_id": "morning_prep_brief"}).status_code == 403

    # 老闆不可私自調高單店月度 AI 算力預算上限
    upd = client.patch(
        "/api/tenants/wan-chai-bistro/policy",
        json={"autonomy_mode": "advisory", "monthly_llm_budget_usd": 3000.0},
    )
    assert upd.status_code == 200
    assert upd.json()["tenant"]["autonomy_mode"] == "advisory"
    assert upd.json()["tenant"]["monthly_llm_budget_usd"] == 220.0

    # 登出後立即失效
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/tenants/wan-chai-bistro/workspace").status_code == 401


def test_founder_login_onboarding_hk_store_and_new_owner_login(client: TestClient):
    # 創辦人不能從單店老闆入口登入
    wrong_portal = _login(
        client,
        "founder@beishan.hk",
        "founder-demo-pass",
        expected_role="owner",
        expected_tenant_slug="wan-chai-bistro",
    )
    assert wrong_portal.status_code == 403

    # 創辦人登入總控台
    login_res = _login(client, "founder@beishan.hk", "founder-demo-pass", expected_role="founder")
    assert login_res.status_code == 200
    assert login_res.json()["user"]["role"] == "founder"
    assert login_res.json()["redirect_to"] == "/founder"

    overview = client.get("/api/founder/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["fleet_summary"]["active_customers"] == 12
    assert body["fleet_summary"]["monthly_recurring_revenue_usd"] > 20000

    # 開通第 13 間香港繁體店名餐廳並設定獨立密碼
    created = client.post(
        "/api/founder/tenants",
        json={
            "name": "中環蘭桂坊小館",
            "owner_name": "張明德",
            "owner_email": "cheung@lkfbistro.hk",
            "owner_password": "lkfbistro-2026",
            "concept": "現代粵菜小館",
            "city": "香港·中環",
            "pos_provider": "eats365_mock",
            "seats": 62,
            "autonomy_mode": "copilot",
            "auto_approve_po_limit": 2000.0,
            "monthly_plan_mrr_usd": 2280.0,
            "seed_demo_data": True,
        },
    )
    assert created.status_code == 201
    slug = created.json()["tenant"]["slug"]
    assert slug.startswith("store-")
    assert created.json()["owner_login"]["login_url"] == f"/r/{slug}/login"

    # 全線定時劇本可正常執行
    fleet = client.post(
        "/api/founder/fleet-playbook",
        json={"playbook_id": "nightly_closeout_pnl", "tenant_slugs": ["wan-chai-bistro", "tst-hotpot"]},
    )
    assert fleet.status_code == 200
    assert fleet.json()["tenants_processed"] == 2

    # 創辦人可只讀查閱審批隊列，但嚴禁代餐廳老闆批核或駁回任何營運操作
    wc_approvals = client.get("/api/tenants/wan-chai-bistro/approvals?status=pending")
    assert wc_approvals.status_code == 200
    pending_list = wc_approvals.json()["approvals"]
    assert len(pending_list) >= 1
    target_apr_id = pending_list[0]["id"]
    assert client.post(
        f"/api/tenants/wan-chai-bistro/approvals/{target_apr_id}/approve",
        json={"note": "Founder should not approve"},
    ).status_code == 403
    assert client.post(
        f"/api/tenants/wan-chai-bistro/approvals/{target_apr_id}/reject",
        json={"note": "Founder should not reject"},
    ).status_code == 403
    still_pending = client.get("/api/tenants/wan-chai-bistro/approvals?status=pending").json()["approvals"]
    assert any(a["id"] == target_apr_id and a["status"] == "pending" for a in still_pending)

    # 創辦人查閱餐廳工作台時，保留完整工具調用軌跡（steps）供診斷巡檢
    founder_ws = client.get("/api/tenants/wan-chai-bistro/workspace")
    assert founder_ws.status_code == 200
    assert len(founder_ws.json()["runs"]) >= 1
    assert len(founder_ws.json()["runs"][0]["steps"]) >= 1

    # 創辦人登出，使用新開通的中環蘭桂坊小館老闆帳號登入
    client.post("/api/auth/logout")
    owner_login = _login(
        client,
        "cheung@lkfbistro.hk",
        "lkfbistro-2026",
        expected_role="owner",
        expected_tenant_slug=slug,
    )
    assert owner_login.status_code == 200

    # 新老闆執行餐牌毛利分析並批核調價（老闆介面不回傳工具調用軌跡 steps）
    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "請分析餐牌毛利矩陣並對銷量最高的人氣薄利菜提出調價建議。"},
    )
    assert chat.status_code == 200
    assert chat.json()["run"]["approvals_created"] >= 1
    assert chat.json()["run"]["steps"] == []

    approvals = client.get(f"/api/tenants/{slug}/approvals?status=pending").json()["approvals"]
    reprice_req = next(a for a in approvals if a["tool_name"] == "update_menu_item_price")
    approved = client.post(
        f"/api/tenants/{slug}/approvals/{reprice_req['id']}/approve",
        json={"note": "同意星期五晚市同步 Eats365 POS 調價"},
    )
    assert approved.status_code == 200
    assert approved.json()["approval"]["status"] == "executed"
    assert approved.json()["approval"]["decision_by"] == "張明德"

    # 新老闆依然無法存取創辦人控制台或灣仔小館
    assert client.get("/api/founder/overview").status_code == 403
    assert client.get("/api/tenants/wan-chai-bistro/workspace").status_code == 403


def test_interactive_weekly_roster_owner_only(client):
    """餐廳老闆可在每週互動更表新增、更換及刪除員工班次；創辦人僅限只讀巡檢（403）。"""
    # 1) 創辦人不可對更表作出任何修改
    assert _login(client, "founder@beishan.hk", "founder-demo-pass", expected_role="founder").status_code == 200
    f_ws = client.get("/api/tenants/wan-chai-bistro/workspace").json()
    sched = f_ws["scheduling"]
    assert len(sched["week_days"]) == 7
    assert len(sched["staff"]) >= 4
    first_date = sched["week_days"][0]["date"]
    existing_shift_id = sched["shifts"][0]["shift_id"]

    assert (
        client.post(
            "/api/tenants/wan-chai-bistro/shifts",
            json={
                "shift_date": first_date,
                "daypart": "午市",
                "role": "樓面侍應",
                "start_time": "11:00",
                "end_time": "15:00",
            },
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/tenants/wan-chai-bistro/shifts/{existing_shift_id}",
            json={"staff_member_id": None},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/tenants/wan-chai-bistro/shifts/{existing_shift_id}").status_code == 403

    # 2) 切換為灣仔小館老闆登入
    client.post("/api/auth/logout")
    assert (
        _login(
            client,
            "lin@wanchaibistro.hk",
            "owner-demo-pass",
            expected_role="owner",
            expected_tenant_slug="wan-chai-bistro",
        ).status_code
        == 200
    )

    ws = client.get("/api/tenants/wan-chai-bistro/workspace").json()
    staff_list = ws["scheduling"]["staff"]
    srv1 = next(m for m in staff_list if m["name"] == "陳嘉儀")
    srv2 = next(m for m in staff_list if m["name"] == "周浩然")
    srv1_h0 = srv1["hours_scheduled_this_week"]
    srv2_h0 = srv2["hours_scheduled_this_week"]

    # 新增 4.0h 午市班次指派予陳嘉儀
    create_resp = client.post(
        "/api/tenants/wan-chai-bistro/shifts",
        json={
            "shift_date": first_date,
            "daypart": "午市",
            "role": "樓面侍應",
            "start_time": "11:00",
            "end_time": "15:00",
            "staff_member_id": srv1["id"],
            "notes": "午市加派樓面",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()["shift"]
    assert created["hours"] == 4.0
    assert created["staff_name"] == "陳嘉儀"
    assert created["status"] == "scheduled"
    after_create_staff = {m["id"]: m for m in create_resp.json()["scheduling"]["staff"]}
    assert after_create_staff[srv1["id"]]["hours_scheduled_this_week"] == round(srv1_h0 + 4.0, 1)

    # 更換班次人手至周浩然，驗證雙方工時同步調整
    swap_resp = client.patch(
        f"/api/tenants/wan-chai-bistro/shifts/{created['shift_id']}",
        json={"staff_member_id": srv2["id"]},
    )
    assert swap_resp.status_code == 200
    assert swap_resp.json()["shift"]["staff_name"] == "周浩然"
    after_swap_staff = {m["id"]: m for m in swap_resp.json()["scheduling"]["staff"]}
    assert after_swap_staff[srv1["id"]]["hours_scheduled_this_week"] == srv1_h0
    assert after_swap_staff[srv2["id"]]["hours_scheduled_this_week"] == round(srv2_h0 + 4.0, 1)

    # 取消指派轉為待補空缺
    unassign_resp = client.patch(
        f"/api/tenants/wan-chai-bistro/shifts/{created['shift_id']}",
        json={"staff_member_id": None},
    )
    assert unassign_resp.status_code == 200
    assert unassign_resp.json()["shift"]["status"] == "open_gap"
    after_unassign_staff = {m["id"]: m for m in unassign_resp.json()["scheduling"]["staff"]}
    assert after_unassign_staff[srv2["id"]]["hours_scheduled_this_week"] == srv2_h0

    # 刪除班次
    del_resp = client.delete(f"/api/tenants/wan-chai-bistro/shifts/{created['shift_id']}")
    assert del_resp.status_code == 200
    assert del_resp.json()["result"]["deleted"] is True
    remaining_ids = {s["shift_id"] for s in del_resp.json()["scheduling"]["shifts"]}
    assert created["shift_id"] not in remaining_ids


def test_list_all_runs_and_recent_12_cap(client):
    """工作台近期執行記錄保留最新 12 筆，而 /runs 端點可分頁查閱全部執行記錄並嚴格遵守角色與跨店隔離。"""
    assert (
        _login(
            client,
            "lin@wanchaibistro.hk",
            "owner-demo-pass",
            expected_role="owner",
            expected_tenant_slug="wan-chai-bistro",
        ).status_code
        == 200
    )

    # 產生超過 12 筆記錄（1 次劇本 + 13 次對話）
    assert client.post(
        "/api/tenants/wan-chai-bistro/agent/playbook",
        json={"playbook_id": "nightly_closeout_pnl"},
    ).status_code == 200
    for i in range(13):
        resp = client.post(
            "/api/tenants/wan-chai-bistro/agent/chat",
            json={"prompt": f"覆盤近7日核心成本率 #{i}"},
        )
        assert resp.status_code == 200

    ws = client.get("/api/tenants/wan-chai-bistro/workspace").json()
    assert len(ws["runs"]) == 12
    assert ws["runs_total_count"] >= 14

    all_runs = client.get("/api/tenants/wan-chai-bistro/runs?limit=50&offset=0").json()
    assert all_runs["total"] == ws["runs_total_count"]
    assert len(all_runs["runs"]) == all_runs["total"]
    assert all(r["steps"] == [] for r in all_runs["runs"])  # 老闆介面不暴露工具調用軌跡

    pb_only = client.get("/api/tenants/wan-chai-bistro/runs?trigger_type=playbook").json()
    assert pb_only["total"] >= 1
    assert all(r["trigger_type"] == "playbook" for r in pb_only["runs"])

    # 關鍵字搜尋（指令文字、繁體劇本名稱、無匹配關鍵字及搭配篩選條件）
    kw_prompt = client.get("/api/tenants/wan-chai-bistro/runs", params={"q": "#7", "limit": 15}).json()
    assert kw_prompt["total"] == 1
    assert kw_prompt["query"] == "#7"
    assert "#7" in kw_prompt["runs"][0]["user_prompt"]
    assert kw_prompt["runs"][0]["steps"] == []

    kw_playbook = client.get("/api/tenants/wan-chai-bistro/runs", params={"q": "埋數", "trigger_type": "playbook"}).json()
    assert kw_playbook["total"] >= 1
    assert kw_playbook["runs"][0]["playbook_name"] == "nightly_closeout_pnl"

    kw_none = client.get("/api/tenants/wan-chai-bistro/runs", params={"q": "絕對不存在的關鍵字XYZ"}).json()
    assert kw_none["total"] == 0
    assert kw_none["runs"] == []

    # 跨店隔離
    assert client.get("/api/tenants/tst-hotpot/runs").status_code == 403

    # 創辦人查閱全部執行記錄時保留 steps
    client.post("/api/auth/logout")
    assert _login(client, "founder@beishan.hk", "founder-demo-pass", expected_role="founder").status_code == 200
    founder_runs = client.get("/api/tenants/wan-chai-bistro/runs?limit=5").json()
    assert founder_runs["total"] == ws["runs_total_count"]
    assert len(founder_runs["runs"]) == 5
    assert len(founder_runs["runs"][0]["steps"]) >= 1


def test_voice_transcription_endpoint_and_health(client, monkeypatch, tmp_path):
    """驗證 /api/health 語音轉錄狀態及 /agent/transcribe 認證、租戶隔離、501 回退與 OpenAI/Gemini 模擬轉錄。"""
    import base64
    from fastapi.testclient import TestClient
    import httpx
    from mise.api.app import create_app
    from mise.config import Settings
    from mise.db import Database

    sample_b64 = base64.b64encode(b"RIFF\x00\x00\x00\x00WAVEfmt mock-audio-payload").decode("ascii")

    # 1) 未設定金鑰時：/api/health 回報 voice_transcription_available=False，且端點強制認證 (401)
    h = client.get("/api/health").json()
    assert h["voice_transcription_available"] is False
    assert (
        client.post(
            "/api/tenants/wan-chai-bistro/agent/transcribe",
            json={"audio_base64": sample_b64, "mime_type": "audio/webm", "language": "zh-HK"},
        ).status_code
        == 401
    )

    # 2) 灣仔小館老闆登入：跨店 403、無效編碼 400、未設金鑰 501
    assert (
        _login(
            client,
            "lin@wanchaibistro.hk",
            "owner-demo-pass",
            expected_role="owner",
            expected_tenant_slug="wan-chai-bistro",
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/tenants/tst-hotpot/agent/transcribe",
            json={"audio_base64": sample_b64, "mime_type": "audio/webm", "language": "zh-HK"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/tenants/wan-chai-bistro/agent/transcribe",
            json={"audio_base64": "not-valid-base64!!!", "mime_type": "audio/webm", "language": "zh-HK"},
        ).status_code
        == 400
    )
    unconfigured = client.post(
        "/api/tenants/wan-chai-bistro/agent/transcribe",
        json={"audio_base64": sample_b64, "mime_type": "audio/webm", "language": "zh-HK"},
    )
    assert unconfigured.status_code == 501

    # 3) 模擬 OpenAI Whisper 轉錄廣東話指令
    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    oai_url = f"sqlite:///{tmp_path / 'oai_voice.db'}"
    openai_settings = Settings(mise_database_url=oai_url, openai_api_key="sk-test-whisper")
    openai_db = Database(oai_url)
    openai_db.create_all()
    with TestClient(create_app(database=openai_db, settings=openai_settings)) as oai_client:
        assert oai_client.get("/api/health").json()["voice_transcription_available"] is True
        assert _login(oai_client, "lin@wanchaibistro.hk", "owner-demo-pass", expected_role="owner").status_code == 200
        monkeypatch.setattr(
            httpx,
            "post",
            lambda *args, **kwargs: _FakeResp({"text": "幫我安排周浩然明日午市做樓面侍應"}),
        )
        res = oai_client.post(
            "/api/tenants/wan-chai-bistro/agent/transcribe",
            json={"audio_base64": sample_b64, "mime_type": "audio/webm;codecs=opus", "language": "zh-HK"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["provider"] == "openai"
        assert "周浩然" in body["transcript"]

    # 4) 模擬 Gemini 語音轉錄
    gem_url = f"sqlite:///{tmp_path / 'gem_voice.db'}"
    gemini_settings = Settings(mise_database_url=gem_url, gemini_api_key="gm-test-audio")
    gemini_db = Database(gem_url)
    gemini_db.create_all()
    with TestClient(create_app(database=gemini_db, settings=gemini_settings)) as gem_client:
        assert gem_client.get("/api/health").json()["voice_transcription_available"] is True
        assert _login(gem_client, "lin@wanchaibistro.hk", "owner-demo-pass", expected_role="owner").status_code == 200
        monkeypatch.setattr(
            httpx,
            "post",
            lambda *args, **kwargs: _FakeResp(
                {"candidates": [{"content": {"parts": [{"text": "將明日晚市樓面改由陳嘉儀當值"}]}}]}
            ),
        )
        res = gem_client.post(
            "/api/tenants/wan-chai-bistro/agent/transcribe",
            json={"audio_base64": sample_b64, "mime_type": "audio/mp4", "language": "zh-HK"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["provider"] == "gemini"
        assert "陳嘉儀" in body["transcript"]



