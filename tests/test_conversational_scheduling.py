from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient


def _login_owner(client: TestClient, email: str, slug: str, password: str = "owner-demo-pass") -> None:
    resp = client.post(
        "/api/auth/login",
        json={
            "email": email,
            "password": password,
            "expected_role": "owner",
            "expected_tenant_slug": slug,
        },
    )
    assert resp.status_code == 200, f"Owner login failed for {email}: {resp.text}"
    assert resp.json()["user"]["role"] == "owner"
    assert resp.json()["user"]["tenant_slug"] == slug


def _get_scheduling(client: TestClient, slug: str) -> dict[str, Any]:
    ws = client.get(f"/api/tenants/{slug}/workspace")
    assert ws.status_code == 200, f"Workspace fetch failed for {slug}: {ws.text}"
    return ws.json()["scheduling"]


def _staff_by_name(scheduling: dict[str, Any], name: str) -> dict[str, Any]:
    return next(member for member in scheduling["staff"] if member["name"] == name)


def test_direct_ai_shift_scheduling_no_overtime(client: TestClient):
    """Test 1: Direct AI shift scheduling (non-OT) auto-executes, updates roster & weekly hours, and hides tool trace."""
    slug = "wan-chai-bistro"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    before = _get_scheduling(client, slug)
    before_ids = {sh["shift_id"] for sh in before["shifts"]}
    before_hours = _staff_by_name(before, "周浩然")["hours_scheduled_this_week"]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排周浩然明日午市做樓面侍應 11:00-15:00"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] == 0
    assert run["steps"] == []
    assert "周浩然" in run["final_response"]

    after = _get_scheduling(client, slug)
    new_shifts = [sh for sh in after["shifts"] if sh["shift_id"] not in before_ids]
    assert len(new_shifts) == 1
    created = new_shifts[0]
    assert created["staff_name"] == "周浩然"
    assert created["shift_date"] == tomorrow
    assert created["daypart"] == "午市"
    assert created["role"] == "樓面侍應"
    assert created["start_time"] == "11:00"
    assert created["end_time"] == "15:00"
    assert created["hours"] == 4.0
    assert created["status"] == "scheduled"

    after_hours = _staff_by_name(after, "周浩然")["hours_scheduled_this_week"]
    assert after_hours == round(before_hours + 4.0, 1)


def test_ai_shift_scheduling_overtime_guardrail_and_approval_execution(client: TestClient):
    """Test 2: AI shift scheduling triggering >40h OT queues approval; owner approval executes & increments hours."""
    slug = "wan-chai-bistro"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    before = _get_scheduling(client, slug)
    before_ids = {sh["shift_id"] for sh in before["shifts"]}
    before_hours = _staff_by_name(before, "王偉文")["hours_scheduled_this_week"]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排王偉文明日晚市做炒鍋師傅 16:30-23:00"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] >= 1
    assert run["steps"] == []

    # Pending approval for schedule_staff_shift must exist, and hours/shifts must not have changed yet
    pending_resp = client.get(f"/api/tenants/{slug}/approvals?status=pending")
    assert pending_resp.status_code == 200
    pending_approvals = pending_resp.json()["approvals"]
    ot_approval = next(
        (a for a in pending_approvals if a["tool_name"] == "schedule_staff_shift"),
        None,
    )
    assert ot_approval is not None, f"Expected pending schedule_staff_shift approval, got: {pending_approvals}"
    assert "王偉文" in ot_approval["title"]
    assert "OT" in ot_approval["policy_reason"] or "加班" in ot_approval["policy_reason"]

    mid = _get_scheduling(client, slug)
    assert _staff_by_name(mid, "王偉文")["hours_scheduled_this_week"] == before_hours
    assert {sh["shift_id"] for sh in mid["shifts"]} == before_ids

    # Owner approves the OT shift request
    approve_resp = client.post(
        f"/api/tenants/{slug}/approvals/{ot_approval['id']}/approve",
        json={"note": "批准王偉文明日晚市炒鍋加班班次"},
    )
    assert approve_resp.status_code == 200
    executed = approve_resp.json()["approval"]
    assert executed["status"] == "executed"
    assert executed["decision_by"] == "林婉清"

    after = _get_scheduling(client, slug)
    new_shifts = [sh for sh in after["shifts"] if sh["shift_id"] not in before_ids]
    assert len(new_shifts) == 1
    created = new_shifts[0]
    assert created["staff_name"] == "王偉文"
    assert created["shift_date"] == tomorrow
    assert created["daypart"] == "晚市"
    assert created["role"] == "炒鍋師傅"
    assert created["start_time"] == "16:30"
    assert created["end_time"] == "23:00"
    assert created["hours"] == 6.5

    after_hours = _staff_by_name(after, "王偉文")["hours_scheduled_this_week"]
    assert after_hours == round(before_hours + 6.5, 1)


def test_ai_conversational_shift_reassignment(client: TestClient):
    """Test 3: Conversational reassignment fills tomorrow's open dinner server shift with 陳嘉儀."""
    slug = "wan-chai-bistro"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    before = _get_scheduling(client, slug)
    before_gaps = before["open_gaps_count"]
    before_hours = _staff_by_name(before, "陳嘉儀")["hours_scheduled_this_week"]
    target_shift = next(
        sh
        for sh in before["shifts"]
        if sh["shift_date"] == tomorrow and sh["daypart"] == "晚市" and sh["role"] == "樓面侍應"
    )
    assert target_shift["status"] == "open_gap"
    shift_hours = target_shift["hours"]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "將明日晚市樓面侍應改由陳嘉儀當值"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] == 0
    assert run["steps"] == []

    after = _get_scheduling(client, slug)
    updated_shift = next(sh for sh in after["shifts"] if sh["shift_id"] == target_shift["shift_id"])
    assert updated_shift["staff_name"] == "陳嘉儀"
    assert updated_shift["status"] in ("covered", "scheduled")
    assert after["open_gaps_count"] == before_gaps - 1

    after_hours = _staff_by_name(after, "陳嘉儀")["hours_scheduled_this_week"]
    assert after_hours == round(before_hours + shift_hours, 1)


def test_ai_conversational_shift_removal(client: TestClient):
    """Test 4: Conversational shift removal deletes tomorrow lunch server shift and restores staff weekly hours."""
    slug = "wan-chai-bistro"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    before = _get_scheduling(client, slug)
    target_shift = next(
        sh
        for sh in before["shifts"]
        if sh["shift_date"] == tomorrow and sh["daypart"] == "午市" and sh["role"] == "樓面侍應"
    )
    assigned_name = target_shift["staff_name"]
    assert assigned_name is not None
    shift_hours = target_shift["hours"]
    before_hours = _staff_by_name(before, assigned_name)["hours_scheduled_this_week"]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "取消明日午市樓面侍應班次"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] == 0
    assert run["steps"] == []

    after = _get_scheduling(client, slug)
    remaining_ids = {sh["shift_id"] for sh in after["shifts"]}
    assert target_shift["shift_id"] not in remaining_ids
    assert len(after["shifts"]) == len(before["shifts"]) - 1

    after_hours = _staff_by_name(after, assigned_name)["hours_scheduled_this_week"]
    assert after_hours == round(before_hours - shift_hours, 1)


def test_advisory_mode_gates_non_overtime_ai_shift_scheduling(client: TestClient):
    """Test 5: Advisory-mode tenant (central-izakaya) queues even non-OT AI shift scheduling for owner approval."""
    slug = "central-izakaya"
    _login_owner(client, "cheng@centralizakaya.hk", slug)

    ws_before = client.get(f"/api/tenants/{slug}/workspace").json()
    assert ws_before["tenant"]["autonomy_mode"] == "advisory"
    before_sched = ws_before["scheduling"]
    before_ids = {sh["shift_id"] for sh in before_sched["shifts"]}
    before_hours = _staff_by_name(before_sched, "周浩然")["hours_scheduled_this_week"]
    assert before_hours + 4.0 <= 40.0  # confirm strictly non-OT

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "幫我安排周浩然明日午市做樓面侍應 11:00-15:00"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] >= 1
    assert run["steps"] == []

    pending_resp = client.get(f"/api/tenants/{slug}/approvals?status=pending")
    assert pending_resp.status_code == 200
    pending_approvals = pending_resp.json()["approvals"]
    advisory_approval = next(
        (a for a in pending_approvals if a["tool_name"] == "schedule_staff_shift"),
        None,
    )
    assert advisory_approval is not None
    assert "顧問模式" in advisory_approval["policy_reason"]

    # Roster and weekly hours remain unchanged until approved
    after_sched = _get_scheduling(client, slug)
    assert {sh["shift_id"] for sh in after_sched["shifts"]} == before_ids
    assert _staff_by_name(after_sched, "周浩然")["hours_scheduled_this_week"] == before_hours


def test_tool_registry_and_english_conversational_scheduling_prompt(client: TestClient):
    """Test 6: /api/tools exposes all 3 conversational scheduling tools and English prompts schedule cleanly."""
    slug = "wan-chai-bistro"
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    tools_resp = client.get("/api/tools")
    assert tools_resp.status_code == 200
    tools_by_name = {t["name"]: t for t in tools_resp.json()["tools"]}
    for tool_name in ("schedule_staff_shift", "reassign_staff_shift", "remove_staff_shift"):
        assert tool_name in tools_by_name, f"Missing tool {tool_name} in /api/tools"
        assert tools_by_name[tool_name]["domain"] == "scheduling"
        assert tools_by_name[tool_name]["risk_level"] == "high_impact"

    before = _get_scheduling(client, slug)
    before_ids = {sh["shift_id"] for sh in before["shifts"]}
    before_hours = _staff_by_name(before, "陳嘉儀")["hours_scheduled_this_week"]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "Schedule 陳嘉儀 for tomorrow lunch server 11:00-15:00"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert run["approvals_created"] == 0
    assert run["steps"] == []

    after = _get_scheduling(client, slug)
    new_shifts = [sh for sh in after["shifts"] if sh["shift_id"] not in before_ids]
    assert len(new_shifts) == 1
    created = new_shifts[0]
    assert created["staff_name"] == "陳嘉儀"
    assert created["shift_date"] == tomorrow
    assert created["daypart"] == "午市"
    assert created["role"] == "樓面侍應"
    assert created["start_time"] == "11:00"
    assert created["end_time"] == "15:00"
    assert created["hours"] == 4.0

    after_hours = _staff_by_name(after, "陳嘉儀")["hours_scheduled_this_week"]
    assert after_hours == round(before_hours + 4.0, 1)


def test_morning_prep_brief_playbook_updates_schedule_and_executes_po_approval(client: TestClient):
    """Test 7: morning_prep_brief playbook mutates schedule live, returns owner-safe metadata, and PO approval creates PurchaseOrder."""
    slug = "wan-chai-bistro"
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    ws_before = client.get(f"/api/tenants/{slug}/workspace").json()
    sched_before = ws_before["scheduling"]
    before_open_shifts = [
        sh for sh in sched_before["shifts"] if sh["status"] in ("open_gap", "callout")
    ]
    assert sched_before["open_gaps_count"] >= 2
    assert len(before_open_shifts) == sched_before["open_gaps_count"]
    before_hours_by_name = {
        m["name"]: m["hours_scheduled_this_week"] for m in sched_before["staff"]
    }
    before_po_ids = {po["id"] for po in ws_before["purchase_orders"]}

    resp = client.post(
        f"/api/tenants/{slug}/agent/playbook",
        json={"playbook_id": "morning_prep_brief"},
    )
    assert resp.status_code == 200, f"Playbook failed: {resp.text}"
    run = resp.json()["run"]
    assert run["steps"] == [], "Owner must not receive internal tool call trace"
    assert "scheduling" in run["domains_mutated"]
    assert run["actions_executed_count"] >= len(before_open_shifts)
    assert run["approvals_created"] >= 1

    ws_after_pb = client.get(f"/api/tenants/{slug}/workspace").json()
    sched_after = ws_after_pb["scheduling"]
    assert sched_after["open_gaps_count"] < sched_before["open_gaps_count"]
    assert sched_after["open_gaps_count"] == 0

    shifts_by_id = {sh["shift_id"]: sh for sh in sched_after["shifts"]}
    expected_added_hours: dict[str, float] = {}
    for orig in before_open_shifts:
        updated = shifts_by_id[orig["shift_id"]]
        assert updated["status"] == "covered"
        assert updated["staff_name"] is not None
        expected_added_hours[updated["staff_name"]] = round(
            expected_added_hours.get(updated["staff_name"], 0.0) + orig["hours"], 1
        )

    for staff_name, added_h in expected_added_hours.items():
        after_h = _staff_by_name(sched_after, staff_name)["hours_scheduled_this_week"]
        assert after_h == round(before_hours_by_name[staff_name] + added_h, 1)

    # Approve the queued supplier PO approval and verify PurchaseOrder is created
    pending = client.get(f"/api/tenants/{slug}/approvals?status=pending").json()["approvals"]
    po_approval = next(
        (a for a in pending if a["tool_name"] == "create_supplier_purchase_order"),
        None,
    )
    assert po_approval is not None, f"Expected pending PO approval, got: {pending}"

    approve_resp = client.post(
        f"/api/tenants/{slug}/approvals/{po_approval['id']}/approve",
        json={"note": "批准開市補貨採購單"},
    )
    assert approve_resp.status_code == 200, f"PO approval failed: {approve_resp.text}"
    assert approve_resp.json()["approval"]["status"] == "executed"

    ws_after_po = client.get(f"/api/tenants/{slug}/workspace").json()
    new_pos = [po for po in ws_after_po["purchase_orders"] if po["id"] not in before_po_ids]
    assert len(new_pos) == 1
    assert new_pos[0]["total_cost"] > 0


def test_chat_typed_playbook_requests_and_menu_review_approval_mutations(client: TestClient):
    """Test 8: Typing playbook requests in unified /agent/chat works and approvals mutate MenuItem & GuestReview in DB."""
    slug = "wan-chai-bistro"
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    # 1) Chat-typed morning prep brief updates schedule live
    sched_before = _get_scheduling(client, slug)
    assert sched_before["open_gaps_count"] >= 2

    chat_morning = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "執行開市備貨與更表簡報"},
    )
    assert chat_morning.status_code == 200
    morning_run = chat_morning.json()["run"]
    assert morning_run["steps"] == []
    assert "scheduling" in morning_run["domains_mutated"]
    assert morning_run["actions_executed_count"] >= 1
    sched_after = _get_scheduling(client, slug)
    assert sched_after["open_gaps_count"] < sched_before["open_gaps_count"]

    # 2) Chat-typed weekly menu engineering queues update_menu_item_price; owner approval mutates MenuItem price
    ws_before_menu = client.get(f"/api/tenants/{slug}/workspace").json()
    menu_before_by_name = {
        item["name"]: item for item in ws_before_menu["menu_engineering"]["items"]
    }

    chat_menu = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "執行每週餐牌毛利矩陣優化"},
    )
    assert chat_menu.status_code == 200
    menu_run = chat_menu.json()["run"]
    assert menu_run["steps"] == []
    assert menu_run["approvals_created"] >= 1

    pending_menu = client.get(f"/api/tenants/{slug}/approvals?status=pending").json()["approvals"]
    menu_approval = next(
        (a for a in pending_menu if a["tool_name"] == "update_menu_item_price"),
        None,
    )
    assert menu_approval is not None, f"Expected pending update_menu_item_price approval, got: {pending_menu}"
    target_item_name = menu_approval["arguments"]["item_name"]
    proposed_price = menu_approval["arguments"]["new_price"]
    assert menu_before_by_name[target_item_name]["price"] != proposed_price

    approve_menu = client.post(
        f"/api/tenants/{slug}/approvals/{menu_approval['id']}/approve",
        json={"note": "批准人氣薄利菜微調售價"},
    )
    assert approve_menu.status_code == 200
    assert approve_menu.json()["approval"]["status"] == "executed"

    ws_after_menu = client.get(f"/api/tenants/{slug}/workspace").json()
    menu_after_by_name = {
        item["name"]: item for item in ws_after_menu["menu_engineering"]["items"]
    }
    assert menu_after_by_name[target_item_name]["price"] == proposed_price

    # 3) Chat-typed reputation sweep queues publish_review_reply for negative review; owner approval mutates GuestReview
    chat_rep = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "執行 OpenRice / Google 口碑巡檢"},
    )
    assert chat_rep.status_code == 200
    rep_run = chat_rep.json()["run"]
    assert rep_run["steps"] == []
    assert rep_run["approvals_created"] >= 1

    pending_rep = client.get(f"/api/tenants/{slug}/approvals?status=pending").json()["approvals"]
    rev_approval = next(
        (a for a in pending_rep if a["tool_name"] == "publish_review_reply"),
        None,
    )
    assert rev_approval is not None, f"Expected pending publish_review_reply approval, got: {pending_rep}"
    target_review_id = rev_approval["arguments"]["review_id"]
    expected_reply = rev_approval["arguments"]["reply_text"]

    approve_rev = client.post(
        f"/api/tenants/{slug}/approvals/{rev_approval['id']}/approve",
        json={"note": "批准公開回覆食評"},
    )
    assert approve_rev.status_code == 200
    assert approve_rev.json()["approval"]["status"] == "executed"

    ws_after_rev = client.get(f"/api/tenants/{slug}/workspace").json()
    rev_after_by_id = {
        r["review_id"]: r for r in ws_after_rev["reviews"]["reviews"]
    }
    assert rev_after_by_id[target_review_id]["reply_status"] == "published"
    assert rev_after_by_id[target_review_id]["reply_text"] == expected_reply


def test_reassign_creates_shift_if_missing_and_returns_updated_shift_dates(client: TestClient):
    """Test 9: Even when tomorrow dinner 樓面侍應 does not exist yet, 將明日晚市樓面改由陳嘉儀當值 creates/assigns it cleanly without touching other roles, and returns updated_shift_dates."""
    slug = "wan-chai-bistro"
    _login_owner(client, "lin@wanchaibistro.hk", slug)

    sched = _get_scheduling(client, slug)
    tomorrow = sched["week_days"][1]["date"]

    # Delete any existing tomorrow dinner server shift first
    for sh in sched["shifts"]:
        if sh["shift_date"] == tomorrow and sh["daypart"] == "晚市" and sh["role"] == "樓面侍應":
            assert client.delete(f"/api/tenants/{slug}/shifts/{sh['shift_id']}").status_code == 200

    sched_before = _get_scheduling(client, slug)
    other_tomorrow_roles_before = [
        (sh["shift_id"], sh["role"], sh["staff_name"])
        for sh in sched_before["shifts"]
        if sh["shift_date"] == tomorrow and not (sh["daypart"] == "晚市" and sh["role"] == "樓面侍應")
    ]

    chat = client.post(
        f"/api/tenants/{slug}/agent/chat",
        json={"prompt": "將明日晚市樓面改由陳嘉儀當值"},
    )
    assert chat.status_code == 200
    run = chat.json()["run"]
    assert "scheduling" in run["domains_mutated"]
    assert tomorrow in run["updated_shift_dates"]

    sched_after = _get_scheduling(client, slug)
    tom_dinner_servers = [
        sh
        for sh in sched_after["shifts"]
        if sh["shift_date"] == tomorrow and sh["daypart"] == "晚市" and sh["role"] == "樓面侍應"
    ]
    assert len(tom_dinner_servers) == 1
    assert tom_dinner_servers[0]["staff_name"] == "陳嘉儀"

    # Other shifts on tomorrow were untouched (no wrong-role reassignment!)
    other_tomorrow_roles_after = [
        (sh["shift_id"], sh["role"], sh["staff_name"])
        for sh in sched_after["shifts"]
        if sh["shift_date"] == tomorrow and not (sh["daypart"] == "晚市" and sh["role"] == "樓面侍應")
    ]
    assert other_tomorrow_roles_after == other_tomorrow_roles_before


