from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.domain import inventory, scheduling
from mise.models import ApprovalRequest, AuditLog, GuestReview, MenuItem, RestaurantTenant, ShiftAssignment


@dataclass(frozen=True)
class PolicyDecision:
    decision: str  # allow | require_approval | deny
    reason: str
    estimated_dollar_impact: float = 0.0
    title: str = ""
    summary: str = ""


def compute_idempotency_key(tenant_id: str, tool_name: str, args: dict[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    raw = f"{tenant_id}:{date.today().isoformat()}:{tool_name}:{canonical}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


class PolicyEngine:
    """結合餐廳自主模式、採購免批限額、加班補鐘紅線及食評回覆護欄，對每次工具調用進行實時合規審核。"""

    def evaluate(
        self,
        db: Session,
        tenant: RestaurantTenant,
        tool_name: str,
        risk_level: str,
        args: dict[str, Any],
    ) -> PolicyDecision:
        if risk_level == "read":
            return PolicyDecision(decision="allow", reason="唯讀查詢工具，自動放行。")

        mode = tenant.autonomy_mode

        if tool_name == "create_supplier_purchase_order":
            supplier = str(args.get("supplier_name", "供應商"))
            items = list(args.get("items", []))
            total_cost, normalized = inventory.preview_purchase_order_total(db, tenant, supplier, items)
            item_summary = "、".join(f"{i['name']} {i['quantity']}{i['unit']}" for i in normalized[:4])
            if len(normalized) > 4:
                item_summary += f" 等共 {len(normalized)} 項"
            title = f"向「{supplier}」發出採購單（HK${total_cost:,.2f}）"
            summary = f"叫貨清單：{item_summary}，預估總額 HK${total_cost:,.2f}。"
            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，所有採購落單均須老闆批核。",
                    estimated_dollar_impact=total_cost,
                    title=title,
                    summary=summary,
                )
            if total_cost > tenant.auto_approve_po_limit:
                return PolicyDecision(
                    decision="require_approval",
                    reason=(
                        f"採購單總額（HK${total_cost:,.2f}）超出自動免批額度"
                        f"（HK${tenant.auto_approve_po_limit:,.2f}）。"
                    ),
                    estimated_dollar_impact=total_cost,
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason=f"採購單總額（HK${total_cost:,.2f}）於免批額度（HK${tenant.auto_approve_po_limit:,.2f}）內，自動發單。",
                estimated_dollar_impact=total_cost,
                title=title,
                summary=summary,
            )

        if tool_name == "log_inventory_waste":
            sku = str(args.get("sku", ""))
            qty = float(args.get("quantity", 0))
            reason_txt = str(args.get("reason", "報損棄置"))
            title = f"登記食材報損：{sku}（{qty}）"
            summary = f"因「{reason_txt}」扣減 SKU {sku} 庫存 {qty}。"
            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，庫存扣減須老闆確認。",
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="低風險報損登記於副駕駛／限額託管模式下自動執行。",
                title=title,
                summary=summary,
            )

        if tool_name == "add_staff_member":
            s_name = str(args.get("name", "")).strip() or "新員工"
            s_role = str(args.get("role", "")).strip() or "樓面侍應"
            rate = float(args.get("hourly_rate", 75.0))
            max_h = float(args.get("max_weekly_hours", 40.0))
            title = f"新增餐廳員工：{s_name}（{s_role}）"
            summary = f"加入員工「{s_name}」，崗位「{s_role}」，時薪 HK${rate:,.2f}/h，每週工時上限 {max_h}h。"
            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，新增員工名單須老闆確認。",
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="新增員工屬常規人事設定，於副駕駛／限額託管模式下自動寫入員工名單。",
                title=title,
                summary=summary,
            )

        if tool_name == "assign_shift_coverage":
            shift_id = str(args.get("shift_id", ""))
            staff_id = args.get("staff_member_id")
            staff_name = args.get("staff_name")
            info = scheduling.evaluate_shift_coverage(
                db,
                tenant,
                shift_id,
                staff_member_id=str(staff_id) if staff_id else None,
                staff_name=str(staff_name) if staff_name else None,
            )
            shift = info["shift"]
            member = info["member"]
            ot = info["overtime_hours"]
            cost = info["estimated_cost"]
            title = f"安排 {member.name} 補位：{shift.shift_date.isoformat()} {shift.daypart} {shift.role}"
            summary = (
                f"更期 {shift.start_time}-{shift.end_time}（{shift.hours}h）。"
                f"編更後本週累計工時 {info['projected_weekly_hours']}h"
                f"（觸發加班 OT {ot}h，預估本更人工 HK${cost:,.2f}）。"
            )
            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，更表改動須老闆批核。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            if ot > 0 and tenant.require_approval_for_overtime:
                return PolicyDecision(
                    decision="require_approval",
                    reason=f"是次補位將觸發 {ot}h 加班工時（1.5倍 OT 薪金），加班審批護欄已攔截。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="是次補位未觸發加班，符合人工成本護欄，自動透過 WhatsApp 通知員工。",
                estimated_dollar_impact=cost,
                title=title,
                summary=summary,
            )

        if tool_name == "schedule_staff_shift":
            shift_date = str(args.get("shift_date", ""))
            daypart = str(args.get("daypart") or "晚市")
            role = str(args.get("role") or "")
            start_time = str(args.get("start_time") or "16:30")
            end_time = str(args.get("end_time") or "23:00")
            staff_id = args.get("staff_member_id")
            staff_name = args.get("staff_name")

            info = scheduling.evaluate_new_shift_schedule(
                db=db,
                tenant=tenant,
                shift_date_str=shift_date,
                daypart=daypart,
                role=role,
                start_time=start_time,
                end_time=end_time,
                staff_member_id=str(staff_id) if staff_id else None,
                staff_name=str(staff_name) if staff_name else None,
            )
            member = info["member"]
            ot = info["overtime_hours"]
            cost = info["estimated_cost"]
            norm_daypart = info["daypart"]
            norm_role = info["role"]
            norm_start = info["start_time"]
            norm_end = info["end_time"]
            staff_label = member.name if member is not None else "待補空缺"
            title = f"新增排班（{staff_label}）：{info['shift_date']} {norm_daypart} {norm_role}"
            if member is not None:
                summary = (
                    f"更期 {norm_start}-{norm_end}（{info['hours']}h），指派 {member.name}。"
                    f"編更後本週累計工時 {info['projected_weekly_hours']}h"
                    f"（觸發加班 OT {ot}h，預估本更人工 HK${cost:,.2f}）。"
                )
            else:
                summary = (
                    f"更期 {norm_start}-{norm_end}（{info['hours']}h），暫設為待補空缺"
                    f"（預估本更人工 HK${cost:,.2f}）。"
                )

            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，新增班次須老闆批核。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            if ot > 0 and tenant.require_approval_for_overtime:
                return PolicyDecision(
                    decision="require_approval",
                    reason=f"新增此班次將令 {staff_label} 觸發 {ot}h 加班工時（1.5倍 OT 薪金），加班審批護欄已攔截。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason=(
                    "是次排班未觸發加班，符合人工成本護欄，自動寫入每週更表並透過 WhatsApp 通知員工。"
                    if member is not None
                    else "新增待補空缺班次未觸發加班，自動寫入每週更表。"
                ),
                estimated_dollar_impact=cost,
                title=title,
                summary=summary,
            )

        if tool_name == "reassign_staff_shift":
            shift_id = str(args.get("shift_id", ""))
            staff_id = args.get("staff_member_id")
            staff_name = args.get("staff_name")

            info = scheduling.evaluate_shift_reassignment(
                db=db,
                tenant=tenant,
                shift_id=shift_id,
                staff_member_id=str(staff_id) if staff_id else None,
                staff_name=str(staff_name) if staff_name else None,
            )
            shift = info["shift"]
            prev_member = info["prev_member"]
            new_member = info["new_member"]
            ot = info["overtime_hours"]
            cost = info["estimated_cost"]
            prev_label = prev_member.name if prev_member is not None else "待補缺口"
            new_label = new_member.name if new_member is not None else "待補空缺"
            title = f"調更安排（{prev_label} → {new_label}）：{shift.shift_date.isoformat()} {shift.daypart} {shift.role}"
            if new_member is not None:
                summary = (
                    f"更期 {shift.start_time}-{shift.end_time}（{shift.hours}h），由「{prev_label}」改由「{new_member.name}」當值。"
                    f"編更後本週累計工時 {info['projected_weekly_hours']}h"
                    f"（觸發加班 OT {ot}h，預估本更人工 HK${cost:,.2f}）。"
                )
            else:
                summary = (
                    f"更期 {shift.start_time}-{shift.end_time}（{shift.hours}h），取消原當值員工「{prev_label}」並改為待補空缺。"
                )

            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，更表調更須老闆批核。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            if ot > 0 and tenant.require_approval_for_overtime:
                return PolicyDecision(
                    decision="require_approval",
                    reason=f"是次調更將令 {new_label} 觸發 {ot}h 加班工時（1.5倍 OT 薪金），加班審批護欄已攔截。",
                    estimated_dollar_impact=cost,
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="是次調更未觸發加班，符合人工成本護欄，自動更新更表並透過 WhatsApp 通知員工。",
                estimated_dollar_impact=cost,
                title=title,
                summary=summary,
            )

        if tool_name == "remove_staff_shift":
            shift_id = str(args.get("shift_id", ""))
            shift = db.scalar(
                select(ShiftAssignment).where(
                    ShiftAssignment.id == shift_id,
                    ShiftAssignment.tenant_id == tenant.id,
                )
            )
            if shift is None:
                raise ValueError(f"找不到班次 '{shift_id}'。")
            staff_label = shift.staff_name or "待補缺口"
            title = f"取消班次：{shift.shift_date.isoformat()} {shift.daypart} {shift.role}（{staff_label}）"
            summary = (
                f"刪除更期 {shift.start_time}-{shift.end_time}（{shift.hours}h），"
                f"原當值：{staff_label}，並同步歸還員工本週已計工時。"
            )
            if mode == "advisory":
                return PolicyDecision(
                    decision="require_approval",
                    reason="現時餐廳處於「顧問模式」，取消班次須老闆批核。",
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="取消班次未增加加班成本，自動更新每週更表並歸還員工工時。",
                title=title,
                summary=summary,
            )

        if tool_name == "publish_review_reply":
            review_id = str(args.get("review_id", ""))
            reply_text = str(args.get("reply_text", ""))
            review = db.scalar(
                select(GuestReview).where(
                    GuestReview.id == review_id,
                    GuestReview.tenant_id == tenant.id,
                )
            )
            if review is None:
                raise ValueError(f"Review '{review_id}' not found for tenant '{tenant.slug}'.")
            title = f"回覆 {review.platform} {review.rating}★ 食評（{review.author_name}）"
            summary = f"擬發佈回覆：「{reply_text}」"
            if mode == "advisory" or review.rating <= 3 or tenant.require_approval_for_guest_comms:
                why = (
                    f"中差評（{review.rating}★）對外公開回覆須由老闆審批後方可發佈。"
                    if review.rating <= 3
                    else "餐廳已開啟「食評回覆須人工審批」護欄。"
                )
                return PolicyDecision(
                    decision="require_approval",
                    reason=why,
                    title=title,
                    summary=summary,
                )
            return PolicyDecision(
                decision="allow",
                reason="好評回覆符合餐廳策略，自動公開發佈。",
                title=title,
                summary=summary,
            )

        if tool_name == "launch_guest_outreach_campaign":
            title_txt = str(args.get("title", "WhatsApp 熟客推廣"))
            segment = str(args.get("segment", "沉睡 VIP 熟客"))
            channel = str(args.get("channel", "WhatsApp Business"))
            recips = int(args.get("estimated_recipients", 95))
            return PolicyDecision(
                decision="require_approval",
                reason="批量熟客推廣／優惠訊息強制要求老闆批核後方可發送。",
                title=f"發送 {channel} 推廣：{title_txt}（預計觸達 {recips} 位）",
                summary=f"目標客群「{segment}」：{args.get('message_body', '')[:180]}",
            )

        if tool_name == "update_menu_item_price":
            item_name = str(args.get("item_name", ""))
            new_price = float(args.get("new_price", 0.0))
            item = db.scalar(
                select(MenuItem).where(MenuItem.tenant_id == tenant.id, MenuItem.name == item_name)
            )
            if item is None:
                raise ValueError(f"Menu item '{item_name}' not found for tenant '{tenant.slug}'.")
            weekly_lift = round((new_price - item.price) * item.weekly_units_sold, 2)
            return PolicyDecision(
                decision="require_approval",
                reason="POS／電子餐牌菜式調價強制要求老闆確認後方可同步。",
                estimated_dollar_impact=abs(weekly_lift),
                title=f"菜式調價「{item.name}」：HK${item.price:.0f} → HK${new_price:.0f}",
                summary=(
                    f"預計週毛利變化：{'+' if weekly_lift >= 0 else ''}HK${weekly_lift:,.2f}。"
                    f"依據：{args.get('rationale', '餐牌毛利矩陣優化')}"
                ),
            )

        return PolicyDecision(
            decision="require_approval",
            reason=f"寫入操作「{tool_name}」預設須由老闆批核。",
            title=f"執行 {tool_name}",
            summary=json.dumps(args, ensure_ascii=False),
        )


def create_or_reuse_approval(
    db: Session,
    tenant: RestaurantTenant,
    run_id: str | None,
    tool_name: str,
    domain: str,
    risk_level: str,
    decision: PolicyDecision,
    args: dict[str, Any],
) -> tuple[ApprovalRequest, bool]:
    """建立人工審批單：若同日已有待批核（pending）的相同操作則直接復用；若先前已執行或駁回則建立新覆寫審批單。"""
    base_key = compute_idempotency_key(tenant.id, tool_name, args)
    existing_pending = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.tenant_id == tenant.id,
            ApprovalRequest.status == "pending",
            ApprovalRequest.idempotency_key.like(f"{base_key}%"),
        )
    )
    if existing_pending is not None:
        return existing_pending, False

    idem_key = base_key
    suffix = 2
    while (
        db.scalar(
            select(ApprovalRequest.id).where(
                ApprovalRequest.tenant_id == tenant.id,
                ApprovalRequest.idempotency_key == idem_key,
            )
        )
        is not None
    ):
        idem_key = f"{base_key}:{suffix}"
        suffix += 1

    req = ApprovalRequest(
        tenant_id=tenant.id,
        run_id=run_id,
        tool_name=tool_name,
        domain=domain,
        risk_level=risk_level,
        title=decision.title or f"批核 {tool_name}",
        summary=decision.summary or json.dumps(args, ensure_ascii=False),
        policy_reason=decision.reason,
        estimated_dollar_impact=decision.estimated_dollar_impact,
        arguments_json=args,
        idempotency_key=idem_key,
        status="pending",
    )
    db.add(req)
    db.flush()
    return req, True


def approve_and_execute(
    db: Session,
    tenant: RestaurantTenant,
    registry: Any,
    connectors: ConnectorBundle,
    approval_id: str,
    decided_by: str,
    note: str = "",
) -> ApprovalRequest:
    """於嚴格租戶隔離下冪等執行已批核動作，避免重複叫貨或重發訊息。"""
    req = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.tenant_id == tenant.id,
        )
    )
    if req is None:
        raise ValueError(f"Approval request '{approval_id}' not found for tenant '{tenant.slug}'.")

    if req.status == "executed":
        return req
    if req.status == "rejected":
        raise ValueError("已駁回的審批單不可再次批准。")

    tool = registry.get(req.tool_name)
    if tool is None:
        raise ValueError(f"Tool '{req.tool_name}' is no longer registered.")

    actor = f"老闆:{decided_by}"
    safe_args = tool.sanitize_arguments(req.arguments_json) if hasattr(tool, "sanitize_arguments") else (req.arguments_json or {})
    result = tool.handler(db=db, tenant=tenant, connectors=connectors, actor=actor, **safe_args)

    req.status = "executed"
    req.decision_by = decided_by
    req.decision_note = note
    req.decided_at = datetime.now(timezone.utc)
    req.execution_result_json = result

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action=f"approved:{req.tool_name}",
            domain=req.domain,
            details_json={"approval_id": req.id, "note": note, "result": result},
        )
    )
    db.flush()
    return req


def reject_approval(
    db: Session,
    tenant: RestaurantTenant,
    approval_id: str,
    decided_by: str,
    note: str = "",
) -> ApprovalRequest:
    req = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.tenant_id == tenant.id,
        )
    )
    if req is None:
        raise ValueError(f"Approval request '{approval_id}' not found for tenant '{tenant.slug}'.")
    if req.status == "executed":
        raise ValueError("已執行的審批單不可駁回。")

    req.status = "rejected"
    req.decision_by = decided_by
    req.decision_note = note
    req.decided_at = datetime.now(timezone.utc)

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=f"老闆:{decided_by}",
            action=f"rejected:{req.tool_name}",
            domain=req.domain,
            details_json={"approval_id": req.id, "note": note},
        )
    )
    db.flush()
    return req
