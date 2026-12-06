from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.models import AuditLog, RestaurantTenant, ShiftAssignment, StaffMember


def get_shift_schedule(
    db: Session,
    tenant: RestaurantTenant,
    days: int = 7,
) -> dict[str, Any]:
    """Inspect upcoming shifts, open gaps/callouts, projected labor spend, and eligible coverage candidates."""
    today = date.today()
    end_date = today + timedelta(days=max(1, min(days, 14)))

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
            select(StaffMember).where(
                StaffMember.tenant_id == tenant.id,
                StaffMember.active.is_(True),
            )
        ).all()
    )
    staff_by_id = {s.id: s for s in staff}

    open_gaps: list[dict[str, Any]] = []
    shift_rows: list[dict[str, Any]] = []
    projected_labor_cost = 0.0
    overtime_staff: list[dict[str, Any]] = []

    for member in staff:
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
        rate = staff_by_id[sh.staff_member_id].hourly_rate if sh.staff_member_id in staff_by_id else 22.0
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
            # Prefer zero-overtime, lowest-cost candidates first
            candidates.sort(key=lambda c: (c["overtime_hours_triggered"], c["estimated_shift_cost"]))
            open_gaps.append({**row, "eligible_candidates": candidates})

    return {
        "tenant": tenant.name,
        "window": f"{today.isoformat()} to {end_date.isoformat()}",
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

    projected_hours = round(member.hours_scheduled_this_week + shift.hours, 1)
    overtime_hours = round(max(0.0, projected_hours - 40.0), 1)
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
    """Assign a staff member to cover an open shift or callout and dispatch SMS notification."""
    info = evaluate_shift_coverage(db, tenant, shift_id, staff_member_id)
    shift: ShiftAssignment = info["shift"]
    member: StaffMember = info["member"]

    shift.staff_member_id = member.id
    shift.staff_name = member.name
    shift.status = "covered"
    if notes:
        shift.notes = notes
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
        "role": shift.role,
        "shift_date": shift.shift_date.isoformat(),
        "overtime_hours": info["overtime_hours"],
        "estimated_cost": info["estimated_cost"],
        "notification": receipt.message,
    }
