from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.models import AuditLog, RestaurantTenant, ShiftAssignment, StaffMember

WEEKDAY_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]


def _normalize_iso_date(raw: str) -> date:
    cleaned = str(raw or "").strip().replace("/", "-")
    if not cleaned:
        raise ValueError("缺少排班日期（YYYY-MM-DD）。")
    parts = cleaned.split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        cleaned = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    return date.fromisoformat(cleaned)


def _normalize_time_str(raw: str | None, fallback: str = "16:30") -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return fallback
    parts = cleaned.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        hh = max(0, min(23, int(parts[0])))
        mm = max(0, min(59, int(parts[1])))
        return f"{hh:02d}:{mm:02d}"
    return fallback


def _normalize_daypart(raw: str | None, start_time: str = "16:30", end_time: str = "23:00") -> str:
    cleaned = str(raw or "").strip()
    lower = cleaned.lower()
    if cleaned in ("午市", "晚市", "全日"):
        return cleaned
    if any(k in lower for k in ("午", "lunch", "midday", "brunch", "morning", "早")):
        return "午市"
    if any(k in lower for k in ("全", "full")):
        return "全日"
    if any(k in lower for k in ("晚", "dinner", "evening", "night", "supper")):
        return "晚市"
    try:
        sh = int(start_time.split(":")[0])
        eh = int(end_time.split(":")[0])
        if sh < 14 and eh <= 16:
            return "午市"
        if sh < 14 and eh >= 19:
            return "全日"
    except Exception:
        pass
    return "晚市"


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


def _serialize_staff_member(member: StaffMember) -> dict[str, Any]:
    return {
        "id": member.id,
        "name": member.name,
        "role": member.role,
        "hourly_rate": member.hourly_rate,
        "max_weekly_hours": member.max_weekly_hours,
        "hours_scheduled_this_week": round(member.hours_scheduled_this_week, 1),
        "phone": member.phone,
        "active": bool(member.active),
    }


def list_staff_members(
    db: Session,
    tenant: RestaurantTenant,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    """列出單間餐廳的實時員工名單。"""
    stmt = select(StaffMember).where(StaffMember.tenant_id == tenant.id)
    if not include_inactive:
        stmt = stmt.where(StaffMember.active.is_(True))
    members = list(db.scalars(stmt.order_by(StaffMember.active.desc(), StaffMember.role, StaffMember.name)).all())
    return [_serialize_staff_member(m) for m in members]


def create_staff_member(
    db: Session,
    tenant: RestaurantTenant,
    name: str,
    role: str,
    hourly_rate: float = 75.0,
    max_weekly_hours: float = 40.0,
    phone: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """為餐廳新增真實員工資料，新增後即可於每週更表及 AI 對話排班中即時指派。"""
    clean_name = str(name or "").strip()
    clean_role = str(role or "").strip() or "樓面侍應"
    clean_phone = str(phone or "").strip()
    if len(clean_name) < 1:
        raise ValueError("請輸入員工姓名。")
    rate = round(float(hourly_rate), 2)
    max_h = round(float(max_weekly_hours), 1)
    if rate <= 0:
        raise ValueError("時薪必須大於 0。")
    if max_h <= 0 or max_h > 100:
        raise ValueError("每週工時上限須介乎 1 至 100 小時。")

    existing_active = list(
        db.scalars(
            select(StaffMember).where(
                StaffMember.tenant_id == tenant.id,
                StaffMember.active.is_(True),
            )
        ).all()
    )
    for m in existing_active:
        if m.name.strip().lower() == clean_name.lower():
            raise ValueError(f"員工「{clean_name}」已在現職名單中，請使用其他姓名或直接編輯現有員工。")

    member = StaffMember(
        tenant_id=tenant.id,
        name=clean_name,
        role=clean_role,
        hourly_rate=rate,
        max_weekly_hours=max_h,
        hours_scheduled_this_week=0.0,
        phone=clean_phone or "+852-9000-0000",
        active=True,
    )
    db.add(member)
    db.flush()
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="create_staff_member",
            domain="scheduling",
            details_json={
                "staff_member_id": member.id,
                "name": member.name,
                "role": member.role,
                "hourly_rate": member.hourly_rate,
                "max_weekly_hours": member.max_weekly_hours,
            },
        )
    )
    db.flush()
    return _serialize_staff_member(member)


def update_staff_member(
    db: Session,
    tenant: RestaurantTenant,
    staff_member_id: str,
    name: str | None = None,
    role: str | None = None,
    hourly_rate: float | None = None,
    max_weekly_hours: float | None = None,
    phone: str | None = None,
    active: bool | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """更新餐廳員工的姓名、崗位、時薪、每週工時上限、聯絡電話或在職狀態。"""
    member = db.scalar(
        select(StaffMember).where(
            StaffMember.id == staff_member_id,
            StaffMember.tenant_id == tenant.id,
        )
    )
    if member is None:
        raise ValueError(f"找不到員工 '{staff_member_id}'。")

    changes: dict[str, Any] = {}
    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("員工姓名不可為空。")
        if clean_name != member.name:
            member.name = clean_name
            changes["name"] = clean_name
            # 同步更新未來班次的員工顯示姓名
            today = date.today()
            upcoming = list(
                db.scalars(
                    select(ShiftAssignment).where(
                        ShiftAssignment.tenant_id == tenant.id,
                        ShiftAssignment.staff_member_id == member.id,
                        ShiftAssignment.shift_date >= today,
                    )
                ).all()
            )
            for sh in upcoming:
                sh.staff_name = clean_name
    if role is not None:
        clean_role = role.strip()
        if clean_role:
            member.role = clean_role
            changes["role"] = clean_role
    if hourly_rate is not None:
        rate = round(float(hourly_rate), 2)
        if rate <= 0:
            raise ValueError("時薪必須大於 0。")
        member.hourly_rate = rate
        changes["hourly_rate"] = rate
    if max_weekly_hours is not None:
        max_h = round(float(max_weekly_hours), 1)
        if max_h <= 0 or max_h > 100:
            raise ValueError("每週工時上限須介乎 1 至 100 小時。")
        member.max_weekly_hours = max_h
        changes["max_weekly_hours"] = max_h
    if phone is not None:
        member.phone = phone.strip()
        changes["phone"] = member.phone
    if active is not None:
        member.active = bool(active)
        changes["active"] = member.active

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="update_staff_member",
            domain="scheduling",
            details_json={"staff_member_id": member.id, "changes": changes},
        )
    )
    db.flush()
    return _serialize_staff_member(member)


def deactivate_staff_member(
    db: Session,
    tenant: RestaurantTenant,
    staff_member_id: str,
    actor: str = "owner",
) -> dict[str, Any]:
    """停用離職員工，並將其未來已排班次轉回待補空缺以確保更表一致。"""
    member = db.scalar(
        select(StaffMember).where(
            StaffMember.id == staff_member_id,
            StaffMember.tenant_id == tenant.id,
        )
    )
    if member is None:
        raise ValueError(f"找不到員工 '{staff_member_id}'。")

    today = date.today()
    upcoming = list(
        db.scalars(
            select(ShiftAssignment).where(
                ShiftAssignment.tenant_id == tenant.id,
                ShiftAssignment.staff_member_id == member.id,
                ShiftAssignment.shift_date >= today,
            )
        ).all()
    )
    unassigned_count = 0
    for sh in upcoming:
        sh.staff_member_id = None
        sh.staff_name = None
        sh.status = "open_gap"
        member.hours_scheduled_this_week = round(max(0.0, member.hours_scheduled_this_week - sh.hours), 1)
        unassigned_count += 1

    member.active = False
    details = {
        "staff_member_id": member.id,
        "name": member.name,
        "role": member.role,
        "unassigned_future_shifts": unassigned_count,
    }
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="deactivate_staff_member",
            domain="scheduling",
            details_json=details,
        )
    )
    db.flush()
    return {"deactivated": True, **details}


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
    db: Session,
    tenant: RestaurantTenant,
    shift_id: str,
    staff_member_id: str | None = None,
    staff_name: str | None = None,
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
    member = _resolve_staff_member(db, tenant, staff_member_id=staff_member_id, staff_name=staff_name)
    if member is None:
        raise ValueError("請指定員工編號（staff_member_id）或姓名（staff_name）以進行補位。")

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
    staff_member_id: str | None = None,
    staff_name: str | None = None,
    notes: str = "",
    actor: str = "agent",
) -> dict[str, Any]:
    """Assign a staff member to cover an open shift or callout and dispatch notification."""
    info = evaluate_shift_coverage(
        db,
        tenant,
        shift_id,
        staff_member_id=staff_member_id,
        staff_name=staff_name,
    )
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
    s_date = _normalize_iso_date(shift_date_str)
    norm_start = _normalize_time_str(start_time, "16:30")
    norm_end = _normalize_time_str(end_time, "23:00")
    norm_daypart = _normalize_daypart(daypart, norm_start, norm_end)
    hours = _compute_hours(norm_start, norm_end)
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

    clean_role = str(role or "").strip() or (member.role if member else "樓面侍應")
    sh = ShiftAssignment(
        tenant_id=tenant.id,
        shift_date=s_date,
        daypart=norm_daypart,
        role=clean_role,
        start_time=norm_start,
        end_time=norm_end,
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
    if staff_member_id and str(staff_member_id).strip():
        sid = str(staff_member_id).strip()
        member = db.scalar(
            select(StaffMember).where(
                StaffMember.id == sid,
                StaffMember.tenant_id == tenant.id,
            )
        )
        if member is None:
            # 某些大模型可能把員工姓名誤填進 staff_member_id，嘗試按姓名救援解析
            fallback = _resolve_staff_member(db, tenant, staff_member_id=None, staff_name=sid)
            if fallback is not None:
                return fallback
            raise ValueError(f"找不到員工 '{sid}'，無法編更。")
        return member

    if staff_name and str(staff_name).strip():
        query = str(staff_name).strip()
        query_l = query.lower()
        candidates = list(
            db.scalars(
                select(StaffMember)
                .where(StaffMember.tenant_id == tenant.id)
                .order_by(StaffMember.active.desc(), StaffMember.name)
            ).all()
        )
        active_cands = [m for m in candidates if m.active] or candidates
        for m in active_cands:
            if m.name.strip().lower() == query_l:
                return m
        partial_matches = [
            m
            for m in active_cands
            if query_l in m.name.strip().lower() or m.name.strip().lower() in query_l
        ]
        if len(partial_matches) == 1:
            return partial_matches[0]
        if len(partial_matches) > 1:
            names_str = "、".join(m.name for m in partial_matches[:5])
            raise ValueError(f"「{query}」同時匹配多位員工（{names_str}），請提供完整姓名。")
        active_names = "、".join(m.name for m in active_cands[:8]) or "（目前尚無員工，請先於更表頁新增員工）"
        raise ValueError(f"找不到名為「{query}」的員工。現職名單：{active_names}。")

    return None


def evaluate_new_shift_schedule(
    db: Session,
    tenant: RestaurantTenant,
    shift_date_str: str,
    daypart: str = "晚市",
    role: str = "",
    start_time: str = "16:30",
    end_time: str = "23:00",
    staff_member_id: str | None = None,
    staff_name: str | None = None,
) -> dict[str, Any]:
    """於新增班次前評估本週累計工時、加班（OT）時數及預估人工開支。"""
    s_date = _normalize_iso_date(shift_date_str)
    norm_start = _normalize_time_str(start_time, "16:30")
    norm_end = _normalize_time_str(end_time, "23:00")
    norm_daypart = _normalize_daypart(daypart, norm_start, norm_end)
    hours = _compute_hours(norm_start, norm_end)
    member = _resolve_staff_member(db, tenant, staff_member_id=staff_member_id, staff_name=staff_name)
    norm_role = str(role or "").strip() or (member.role if member is not None else "樓面侍應")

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
        "daypart": norm_daypart,
        "role": norm_role,
        "start_time": norm_start,
        "end_time": norm_end,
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
    role: str = "",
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
    norm_daypart = info["daypart"]
    norm_role = info["role"]
    norm_start = info["start_time"]
    norm_end = info["end_time"]
    created = create_shift_assignment(
        db=db,
        tenant=tenant,
        shift_date_str=info["shift_date"],
        daypart=norm_daypart,
        role=norm_role,
        start_time=norm_start,
        end_time=norm_end,
        staff_member_id=member.id if member else None,
        notes=notes,
        actor=actor,
    )

    if member is not None:
        shift_summary = f"{created['shift_date']} {norm_daypart} {norm_role} ({norm_start}-{norm_end})"
        receipt = connectors.messaging.notify_staff_shift(
            tenant_slug=tenant.slug,
            staff_name=member.name,
            phone=member.phone,
            shift_summary=shift_summary,
        )
        notification = receipt.message
    else:
        notification = f"已新增待補空缺更期：{created['shift_date']} {norm_daypart} {norm_role}（{norm_start}-{norm_end}，{created['hours']}h）。"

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

