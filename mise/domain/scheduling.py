from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.models import AuditLog, RestaurantTenant, ShiftAssignment, StaffMember

WEEKDAY_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]


def _compute_hours(start_time: str, end_time: str, fallback: float = 6.0) -> float:
    try:
        sh, sm = (int(x) for x in start_time.split(":", 1))
        eh, em = (int(x) for x in end_time.split(":", 1))
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        if end_min <= start_min:
            end_min += 24 * 60
        return round((end_min - start_min) / 60.0, 1)
    except Exception:
        return fallback


def get_shift_schedule(
    db: Session,
    tenant: RestaurantTenant,
    days: int = 7,
) -> dict[str, Any]:
    """查詢每週更表、待補缺口／請假更期、預計人工開支及員工名單。"""
    today = date.today()
    span = max(1, min(days, 14))
    end_date = today + timedelta(days=span - 1)

    shifts = list(
        db.scalars(
            select(ShiftAssignment)
            .where(
                ShiftAssignment.tenant_id == tenant.id,
                ShiftAssignment.shift_date >= today,
                ShiftAssignment.shift_date <= end_date,
            )
            .order_by(ShiftAssignment.shift_date, ShiftAssignment.start_time)
        ).all()
    )
    staff = list(
        db.scalars(
            select(StaffMember)
            .where(
                StaffMember.tenant_id == tenant.id,
                StaffMember.active.is_(True),
            )
            .order_by(StaffMember.role, StaffMember.name)
        ).all()
    )
    staff_by_id = {s.id: s for s in staff}

    week_days = [
        {
            "date": (today + timedelta(days=i)).isoformat(),
            "weekday": WEEKDAY_ZH[(today + timedelta(days=i)).weekday()],
            "label": f"{(today + timedelta(days=i)).month}/{(today + timedelta(days=i)).day}",
            "is_today": i == 0,
        }
        for i in range(span)
    ]

    open_gaps: list[dict[str, Any]] = []
    shift_rows: list[dict[str, Any]] = []
    projected_labor_cost = 0.0
    overtime_staff: list[dict[str, Any]] = []
    staff_rows: list[dict[str, Any]] = []

    for member in staff:
        staff_rows.append(
            {
                "id": member.id,
                "name": member.name,
                "role": member.role,
                "hourly_rate": member.hourly_rate,
                "max_weekly_hours": member.max_weekly_hours,
                "hours_scheduled_this_week": round(member.hours_scheduled_this_week, 1),
                "phone": member.phone,
            }
        )
        if member.hours_scheduled_this_week >= member.max_weekly_hours - 2:
            overtime_staff.append(
                {
                    "staff_id": member.id,
                    "name": member.name,
                    "role": member.role,
                    "hours_scheduled": member.hours_scheduled_this_week,
                    "max_weekly_hours": member.max_weekly_hours,
                }
            )

    for sh in shifts:
        rate = staff_by_id[sh.staff_member_id].hourly_rate if sh.staff_member_id in staff_by_id else 82.0
        est_cost = round(sh.hours * rate, 2)
        if sh.status in ("scheduled", "covered"):
            projected_labor_cost += est_cost

        row = {
            "shift_id": sh.id,
            "shift_date": sh.shift_date.isoformat(),
            "daypart": sh.daypart,
            "role": sh.role,
            "start_time": sh.start_time,
            "end_time": sh.end_time,
            "hours": sh.hours,
            "staff_member_id": sh.staff_member_id,
            "staff_name": sh.staff_name,
            "status": sh.status,
            "notes": sh.notes,
            "estimated_cost": est_cost,
        }
        shift_rows.append(row)

        if sh.status in ("open_gap", "callout"):
            candidates = []
            for member in staff:
                if member.role.lower() != sh.role.lower():
                    continue
                new_total_hours = member.hours_scheduled_this_week + sh.hours
                overtime_hours = max(0.0, new_total_hours - 40.0)
                reg_hours = max(0.0, sh.hours - overtime_hours)
                shift_cost = round(reg_hours * member.hourly_rate + overtime_hours * member.hourly_rate * 1.5, 2)
                candidates.append(
                    {
                        "staff_member_id": member.id,
                        "name": member.name,
                        "role": member.role,
                        "current_weekly_hours": member.hours_scheduled_this_week,
                        "overtime_hours_triggered": round(overtime_hours, 1),
                        "estimated_shift_cost": shift_cost,
                    }
                )
            candidates.sort(key=lambda c: (c["overtime_hours_triggered"], c["estimated_shift_cost"]))
            open_gaps.append({**row, "eligible_candidates": candidates})

    return {
        "tenant": tenant.name,
        "window": f"{today.isoformat()} 至 {end_date.isoformat()}",
        "week_days": week_days,
        "staff": staff_rows,
        "total_shifts": len(shift_rows),
        "open_gaps_count": len(open_gaps),
        "projected_labor_cost_usd": round(projected_labor_cost, 2),
        "near_overtime_staff": overtime_staff,
        "open_gaps": open_gaps,
        "shifts": shift_rows,
    }


def evaluate_shift_coverage(
    db: Session, tenant: RestaurantTenant, shift_id: str, staff_member_id: str
) -> dict[str, Any]:
    """Compute overtime & cost impact before executing shift coverage."""
    shift = db.scalar(
        select(ShiftAssignment).where(
            ShiftAssignment.id == shift_id,
            ShiftAssignment.tenant_id == tenant.id,
        )
    )
    if shift is None:
        raise ValueError(f"Shift '{shift_id}' not found for tenant '{tenant.slug}'.")
    member = db.scalar(
        select(StaffMember).where(
            StaffMember.id == staff_member_id,
            StaffMember.tenant_id == tenant.id,
        )
    )
    if member is None:
        raise ValueError(f"Staff member '{staff_member_id}' not found for tenant '{tenant.slug}'.")

    if shift.staff_member_id == member.id:
        projected_hours = round(member.hours_scheduled_this_week, 1)
        overtime_hours = 0.0
        estimated_cost = round(shift.hours * member.hourly_rate, 2)
    else:
        projected_hours = round(member.hours_scheduled_this_week + shift.hours, 1)
        overtime_hours = round(min(shift.hours, max(0.0, projected_hours - 40.0)), 1)
        regular_hours = round(max(0.0, shift.hours - overtime_hours), 1)
        estimated_cost = round(regular_hours * member.hourly_rate + overtime_hours * member.hourly_rate * 1.5, 2)
    return {
        "shift": shift,
        "member": member,
        "projected_weekly_hours": projected_hours,
        "overtime_hours": overtime_hours,
        "estimated_cost": estimated_cost,
    }


def assign_shift_coverage(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    shift_id: str,
    staff_member_id: str,
    notes: str = "",
    actor: str = "agent",
) -> dict[str, Any]:
    """Assign a staff member to cover an open shift or callout and dispatch notification."""
    info = evaluate_shift_coverage(db, tenant, shift_id, staff_member_id)
    shift: ShiftAssignment = info["shift"]
    member: StaffMember = info["member"]

    prev_member_id = shift.staff_member_id
    if prev_member_id and prev_member_id != member.id:
        prev_member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == prev_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if prev_member is not None:
            prev_member.hours_scheduled_this_week = round(
                max(0.0, prev_member.hours_scheduled_this_week - shift.hours), 1
            )

    shift.staff_member_id = member.id
    shift.staff_name = member.name
    shift.status = "covered"
    if notes:
        shift.notes = notes
    if prev_member_id != member.id:
        member.hours_scheduled_this_week = info["projected_weekly_hours"]

    shift_summary = f"{shift.shift_date.isoformat()} {shift.daypart} {shift.role} ({shift.start_time}-{shift.end_time})"
    receipt = connectors.messaging.notify_staff_shift(
        tenant_slug=tenant.slug,
        staff_name=member.name,
        phone=member.phone,
        shift_summary=shift_summary,
    )

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="assign_shift_coverage",
            domain="scheduling",
            details_json={
                "shift_id": shift.id,
                "staff_member_id": member.id,
                "staff_name": member.name,
                "overtime_hours": info["overtime_hours"],
                "estimated_cost": info["estimated_cost"],
                "notification_id": receipt.external_id,
            },
        )
    )
    db.flush()
    return {
        "shift_id": shift.id,
        "assigned_to": member.name,
        "staff_member_id": member.id,
        "role": shift.role,
        "daypart": shift.daypart,
        "start_time": shift.start_time,
        "end_time": shift.end_time,
        "hours": shift.hours,
        "shift_date": shift.shift_date.isoformat(),
        "status": shift.status,
        "projected_weekly_hours": member.hours_scheduled_this_week,
        "overtime_hours": info["overtime_hours"],
        "estimated_cost": info["estimated_cost"],
        "notification": receipt.message,
    }


def create_shift_assignment(
    db: Session,
    tenant: RestaurantTenant,
    shift_date_str: str,
    daypart: str,
    role: str,
    start_time: str,
    end_time: str,
    staff_member_id: str | None = None,
    notes: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """老闆於每週更表新增班次，可即時指派員工或設為待補缺口。"""
    s_date = date.fromisoformat(shift_date_str)
    hours = _compute_hours(start_time, end_time)
    member: StaffMember | None = None
    if staff_member_id:
        member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == staff_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if member is None:
            raise ValueError("找不到該員工，無法加入更表。")
        member.hours_scheduled_this_week = round(member.hours_scheduled_this_week + hours, 1)

    sh = ShiftAssignment(
        tenant_id=tenant.id,
        shift_date=s_date,
        daypart=daypart,
        role=role,
        start_time=start_time,
        end_time=end_time,
        hours=hours,
        staff_member_id=member.id if member else None,
        staff_name=member.name if member else None,
        status="scheduled" if member else "open_gap",
        notes=notes,
    )
    db.add(sh)
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="create_shift_assignment",
            domain="scheduling",
            details_json={
                "shift_date": s_date.isoformat(),
                "daypart": daypart,
                "role": role,
                "hours": hours,
                "staff_name": member.name if member else None,
            },
        )
    )
    db.flush()
    return {
        "shift_id": sh.id,
        "shift_date": sh.shift_date.isoformat(),
        "daypart": sh.daypart,
        "role": sh.role,
        "start_time": sh.start_time,
        "end_time": sh.end_time,
        "hours": sh.hours,
        "staff_member_id": sh.staff_member_id,
        "staff_name": sh.staff_name,
        "status": sh.status,
        "notes": sh.notes,
    }


def reassign_shift_staff(
    db: Session,
    tenant: RestaurantTenant,
    shift_id: str,
    staff_member_id: str | None = None,
    notes: str | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """老闆於每週更表直接更換、指派或取消班次員工，同步更新雙方每週工時。"""
    sh = db.scalar(
        select(ShiftAssignment).where(
            ShiftAssignment.id == shift_id,
            ShiftAssignment.tenant_id == tenant.id,
        )
    )
    if sh is None:
        raise ValueError(f"找不到班次 '{shift_id}'。")

    prev_member_id = sh.staff_member_id
    prev_name = sh.staff_name

    # 歸還原員工本更工時
    if prev_member_id and prev_member_id != staff_member_id:
        prev_member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == prev_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if prev_member is not None:
            prev_member.hours_scheduled_this_week = round(
                max(0.0, prev_member.hours_scheduled_this_week - sh.hours), 1
            )

    new_member: StaffMember | None = None
    if staff_member_id:
        new_member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == staff_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if new_member is None:
            raise ValueError("找不到指定員工，無法編更。")
        if prev_member_id != new_member.id:
            new_member.hours_scheduled_this_week = round(new_member.hours_scheduled_this_week + sh.hours, 1)
        sh.staff_member_id = new_member.id
        sh.staff_name = new_member.name
        sh.status = "covered" if sh.status in ("callout", "open_gap") else "scheduled"
    else:
        sh.staff_member_id = None
        sh.staff_name = None
        sh.status = "open_gap"

    if notes is not None:
        sh.notes = notes

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="reassign_shift_staff",
            domain="scheduling",
            details_json={
                "shift_id": sh.id,
                "previous_staff": prev_name,
                "new_staff": new_member.name if new_member else None,
                "status": sh.status,
            },
        )
    )
    db.flush()
    return {
        "shift_id": sh.id,
        "shift_date": sh.shift_date.isoformat(),
        "daypart": sh.daypart,
        "role": sh.role,
        "staff_member_id": sh.staff_member_id,
        "staff_name": sh.staff_name,
        "status": sh.status,
        "notes": sh.notes,
    }


def delete_shift_assignment(
    db: Session,
    tenant: RestaurantTenant,
    shift_id: str,
    actor: str = "owner",
) -> dict[str, Any]:
    """刪除指定班次並歸還該員工已計工時。"""
    sh = db.scalar(
        select(ShiftAssignment).where(
            ShiftAssignment.id == shift_id,
            ShiftAssignment.tenant_id == tenant.id,
        )
    )
    if sh is None:
        raise ValueError(f"找不到班次 '{shift_id}'。")

    if sh.staff_member_id:
        member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == sh.staff_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if member is not None:
            member.hours_scheduled_this_week = round(max(0.0, member.hours_scheduled_this_week - sh.hours), 1)

    details = {
        "shift_id": sh.id,
        "shift_date": sh.shift_date.isoformat(),
        "role": sh.role,
        "staff_name": sh.staff_name,
    }
    db.delete(sh)
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="delete_shift_assignment",
            domain="scheduling",
            details_json=details,
        )
    )
    db.flush()
    return {"deleted": True, **details}


def _resolve_staff_member(
    db: Session,
    tenant: RestaurantTenant,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> StaffMember | None:
    """依員工 ID 或姓名（精確／模糊）於單一餐廳租戶內解析員工記錄。"""
    if staff_member_id:
        member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == staff_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if member is None:
            raise ValueError(f"找不到員工 '{staff_member_id}'，無法編更。")
        return member

    if staff_name and staff_name.strip():
        query = staff_name.strip()
        query_l = query.lower()
        candidates = list(
            db.scalars(
                select(StaffMember)
                .where(StaffMember.tenant_id == tenant.id)
                .order_by(StaffMember.active.desc(), StaffMember.name)
            ).all()
        )
        for m in candidates:
            if m.name.strip().lower() == query_l:
                return m
        for m in candidates:
            m_l = m.name.strip().lower()
            if query_l in m_l or m_l in query_l:
                return m
        raise ValueError(f"找不到名為「{query}」的員工，請確認員工名單。")

    return None


def evaluate_new_shift_schedule(
    db: Session,
    tenant: RestaurantTenant,
    shift_date_str: str,
    daypart: str,
    role: str,
    start_time: str,
    end_time: str,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> dict[str, Any]:
    """於新增班次前評估本週累計工時、加班（OT）時數及預估人工開支。"""
    s_date = date.fromisoformat(shift_date_str)
    hours = _compute_hours(start_time, end_time)
    member = _resolve_staff_member(db, tenant, staff_member_id=staff_member_id, staff_name=staff_name)

    if member is not None:
        projected_weekly_hours = round(member.hours_scheduled_this_week + hours, 1)
        overtime_hours = round(min(hours, max(0.0, projected_weekly_hours - 40.0)), 1)
        regular_hours = round(max(0.0, hours - overtime_hours), 1)
        estimated_cost = round(regular_hours * member.hourly_rate + overtime_hours * member.hourly_rate * 1.5, 2)
    else:
        projected_weekly_hours = 0.0
        overtime_hours = 0.0
        estimated_cost = round(hours * 82.0, 2)

    return {
        "shift_date": s_date.isoformat(),
        "daypart": daypart,
        "role": role,
        "start_time": start_time,
        "end_time": end_time,
        "hours": hours,
        "member": member,
        "projected_weekly_hours": projected_weekly_hours,
        "overtime_hours": overtime_hours,
        "estimated_cost": estimated_cost,
    }


def evaluate_shift_reassignment(
    db: Session,
    tenant: RestaurantTenant,
    shift_id: str,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> dict[str, Any]:
    """於調更／換人前評估新當值員工的本週工時、加班（OT）影響及人工成本。"""
    shift = db.scalar(
        select(ShiftAssignment).where(
            ShiftAssignment.id == shift_id,
            ShiftAssignment.tenant_id == tenant.id,
        )
    )
    if shift is None:
        raise ValueError(f"找不到班次 '{shift_id}'。")

    prev_member: StaffMember | None = None
    if shift.staff_member_id:
        prev_member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == shift.staff_member_id,
                StaffMember.tenant_id == tenant.id,
            )
        )

    new_member = _resolve_staff_member(db, tenant, staff_member_id=staff_member_id, staff_name=staff_name)

    if new_member is not None:
        if prev_member is not None and prev_member.id == new_member.id:
            projected_weekly_hours = round(new_member.hours_scheduled_this_week, 1)
            overtime_hours = 0.0
            estimated_cost = round(shift.hours * new_member.hourly_rate, 2)
        else:
            projected_weekly_hours = round(new_member.hours_scheduled_this_week + shift.hours, 1)
            overtime_hours = round(min(shift.hours, max(0.0, projected_weekly_hours - 40.0)), 1)
            regular_hours = round(max(0.0, shift.hours - overtime_hours), 1)
            estimated_cost = round(
                regular_hours * new_member.hourly_rate + overtime_hours * new_member.hourly_rate * 1.5, 2
            )
    else:
        projected_weekly_hours = 0.0
        overtime_hours = 0.0
        estimated_cost = 0.0

    return {
        "shift": shift,
        "prev_member": prev_member,
        "new_member": new_member,
        "projected_weekly_hours": projected_weekly_hours,
        "overtime_hours": overtime_hours,
        "estimated_cost": estimated_cost,
    }


def schedule_shift_via_agent(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    shift_date: str,
    daypart: str = "晚市",
    role: str = "樓面侍應",
    start_time: str = "16:30",
    end_time: str = "23:00",
    staff_member_id: str | None = None,
    staff_name: str | None = None,
    notes: str = "",
    actor: str = "agent",
) -> dict[str, Any]:
    """由智能體新增排班並透過 WhatsApp 通知指定員工。"""
    info = evaluate_new_shift_schedule(
        db=db,
        tenant=tenant,
        shift_date_str=shift_date,
        daypart=daypart,
        role=role,
        start_time=start_time,
        end_time=end_time,
        staff_member_id=staff_member_id,
        staff_name=staff_name,
    )
    member: StaffMember | None = info["member"]
    created = create_shift_assignment(
        db=db,
        tenant=tenant,
        shift_date_str=info["shift_date"],
        daypart=daypart,
        role=role,
        start_time=start_time,
        end_time=end_time,
        staff_member_id=member.id if member else None,
        notes=notes,
        actor=actor,
    )

    if member is not None:
        shift_summary = f"{created['shift_date']} {daypart} {role} ({start_time}-{end_time})"
        receipt = connectors.messaging.notify_staff_shift(
            tenant_slug=tenant.slug,
            staff_name=member.name,
            phone=member.phone,
            shift_summary=shift_summary,
        )
        notification = receipt.message
    else:
        notification = f"已新增待補空缺更期：{created['shift_date']} {daypart} {role}（{start_time}-{end_time}，{created['hours']}h）。"

    return {
        **created,
        "projected_weekly_hours": info["projected_weekly_hours"],
        "overtime_hours": info["overtime_hours"],
        "estimated_cost": info["estimated_cost"],
        "notification": notification,
    }


def reassign_shift_via_agent(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    shift_id: str,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
    notes: str | None = None,
    actor: str = "agent",
) -> dict[str, Any]:
    """由智能體調更／換人並透過 WhatsApp 通知新當值員工。"""
    info = evaluate_shift_reassignment(
        db=db,
        tenant=tenant,
        shift_id=shift_id,
        staff_member_id=staff_member_id,
        staff_name=staff_name,
    )
    shift: ShiftAssignment = info["shift"]
    prev_member: StaffMember | None = info["prev_member"]
    new_member: StaffMember | None = info["new_member"]

    updated = reassign_shift_staff(
        db=db,
        tenant=tenant,
        shift_id=shift_id,
        staff_member_id=new_member.id if new_member else None,
        notes=notes,
        actor=actor,
    )

    if new_member is not None:
        shift_summary = f"{updated['shift_date']} {updated['daypart']} {updated['role']} ({shift.start_time}-{shift.end_time})"
        receipt = connectors.messaging.notify_staff_shift(
            tenant_slug=tenant.slug,
            staff_name=new_member.name,
            phone=new_member.phone,
            shift_summary=shift_summary,
        )
        notification = receipt.message
    else:
        prev_label = prev_member.name if prev_member else "未指派"
        notification = (
            f"已取消原當值員工（{prev_label}），並將 {updated['shift_date']} {updated['daypart']} "
            f"{updated['role']}（{shift.start_time}-{shift.end_time}）設為待補缺口。"
        )

    return {
        **updated,
        "start_time": shift.start_time,
        "end_time": shift.end_time,
        "hours": shift.hours,
        "previous_staff_name": prev_member.name if prev_member else None,
        "projected_weekly_hours": info["projected_weekly_hours"],
        "overtime_hours": info["overtime_hours"],
        "estimated_cost": info["estimated_cost"],
        "notification": notification,
    }


def remove_shift_via_agent(
    db: Session,
    tenant: RestaurantTenant,
    shift_id: str,
    actor: str = "agent",
) -> dict[str, Any]:
    """由智能體取消並刪除指定班次，同時歸還員工本週工時。"""
    sh = db.scalar(
        select(ShiftAssignment).where(
            ShiftAssignment.id == shift_id,
            ShiftAssignment.tenant_id == tenant.id,
        )
    )
    daypart = sh.daypart if sh is not None else ""
    start_time = sh.start_time if sh is not None else ""
    end_time = sh.end_time if sh is not None else ""
    hours = sh.hours if sh is not None else 0.0

    deleted = delete_shift_assignment(db=db, tenant=tenant, shift_id=shift_id, actor=actor)
    staff_label = deleted.get("staff_name") or "待補缺口"
    time_span = f"{start_time}-{end_time}，" if start_time and end_time else ""
    notification = (
        f"已取消並刪除班次：{deleted['shift_date']} {daypart} {deleted['role']}"
        f"（{time_span}原當值：{staff_label}），已同步歸還本週工時。"
    )
    return {
        **deleted,
        "daypart": daypart,
        "start_time": start_time,
        "end_time": end_time,
        "hours": hours,
        "notification": notification,
    }

