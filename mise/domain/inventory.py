from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.connectors.interfaces import ConnectorBundle
from mise.models import AuditLog, InventoryItem, PurchaseOrder, RestaurantTenant, WasteLog


def get_inventory_status(
    db: Session,
    tenant: RestaurantTenant,
    low_stock_only: bool = False,
    category: str | None = None,
) -> dict[str, Any]:
    """Inspect live inventory, below-par alerts, expiring stock, and supplier-grouped reorder needs."""
    stmt = select(InventoryItem).where(InventoryItem.tenant_id == tenant.id)
    if category:
        stmt = stmt.where(InventoryItem.category == category.lower())
    stmt = stmt.order_by(InventoryItem.category, InventoryItem.name)
    items = list(db.scalars(stmt).all())

    today = date.today()
    expiring_cutoff = today + timedelta(days=3)

    rows: list[dict[str, Any]] = []
    below_par: list[dict[str, Any]] = []
    expiring_soon: list[dict[str, Any]] = []
    reorder_by_supplier: dict[str, dict[str, Any]] = {}
    total_inventory_value = 0.0

    for item in items:
        item_value = round(item.on_hand * item.unit_cost, 2)
        total_inventory_value += item_value
        is_below_reorder = item.on_hand <= item.reorder_point
        suggested_qty = max(0.0, math.ceil(item.par_level - item.on_hand)) if is_below_reorder else 0.0
        est_order_cost = round(suggested_qty * item.unit_cost, 2)
        is_expiring = bool(item.expires_on and item.expires_on <= expiring_cutoff and item.on_hand > 0)

        row = {
            "id": item.id,
            "sku": item.sku,
            "name": item.name,
            "category": item.category,
            "unit": item.unit,
            "on_hand": item.on_hand,
            "par_level": item.par_level,
            "reorder_point": item.reorder_point,
            "unit_cost": item.unit_cost,
            "supplier_name": item.supplier_name,
            "lead_time_days": item.lead_time_days,
            "expires_on": item.expires_on.isoformat() if item.expires_on else None,
            "below_reorder_point": is_below_reorder,
            "suggested_reorder_qty": suggested_qty,
            "estimated_reorder_cost": est_order_cost,
            "expiring_soon": is_expiring,
        }

        if is_below_reorder:
            below_par.append(row)
            grp = reorder_by_supplier.setdefault(
                item.supplier_name,
                {"supplier_name": item.supplier_name, "items": [], "estimated_total": 0.0},
            )
            grp["items"].append(
                {
                    "sku": item.sku,
                    "name": item.name,
                    "quantity": suggested_qty,
                    "unit": item.unit,
                    "unit_cost": item.unit_cost,
                    "line_total": est_order_cost,
                }
            )
            grp["estimated_total"] = round(grp["estimated_total"] + est_order_cost, 2)

        if is_expiring:
            expiring_soon.append(
                {
                    "sku": item.sku,
                    "name": item.name,
                    "on_hand": item.on_hand,
                    "unit": item.unit,
                    "expires_on": item.expires_on.isoformat() if item.expires_on else None,
                    "at_risk_value": item_value,
                }
            )

        if not low_stock_only or is_below_reorder:
            rows.append(row)

    recent_waste = list(
        db.scalars(
            select(WasteLog)
            .where(WasteLog.tenant_id == tenant.id)
            .order_by(WasteLog.logged_at.desc())
            .limit(10)
        ).all()
    )
    recent_waste_cost = round(sum(w.cost_impact for w in recent_waste), 2)

    return {
        "tenant": tenant.name,
        "total_skus": len(items),
        "total_inventory_value": round(total_inventory_value, 2),
        "below_reorder_count": len(below_par),
        "expiring_soon_count": len(expiring_soon),
        "recent_waste_cost_usd": recent_waste_cost,
        "items": rows,
        "expiring_soon": expiring_soon,
        "suggested_purchase_orders": list(reorder_by_supplier.values()),
    }


def preview_purchase_order_total(
    db: Session, tenant: RestaurantTenant, supplier_name: str, items: list[dict[str, Any]]
) -> tuple[float, list[dict[str, Any]]]:
    """Validate SKUs under tenant scope and compute authoritative line totals."""
    sku_list = [str(entry["sku"]) for entry in items]
    db_items = {
        inv.sku: inv
        for inv in db.scalars(
            select(InventoryItem).where(
                InventoryItem.tenant_id == tenant.id,
                InventoryItem.sku.in_(sku_list),
            )
        ).all()
    }
    normalized: list[dict[str, Any]] = []
    total = 0.0
    for entry in items:
        sku = str(entry["sku"])
        qty = float(entry["quantity"])
        if qty <= 0:
            raise ValueError(f"Quantity must be positive for SKU {sku}.")
        inv = db_items.get(sku)
        if inv is None:
            raise ValueError(f"SKU '{sku}' not found in tenant '{tenant.slug}' inventory.")
        line_total = round(qty * inv.unit_cost, 2)
        total += line_total
        normalized.append(
            {
                "sku": inv.sku,
                "name": inv.name,
                "quantity": qty,
                "unit": inv.unit,
                "unit_cost": inv.unit_cost,
                "line_total": line_total,
                "lead_time_days": inv.lead_time_days,
            }
        )
    return round(total, 2), normalized


def create_supplier_purchase_order(
    db: Session,
    tenant: RestaurantTenant,
    connectors: ConnectorBundle,
    supplier_name: str,
    items: list[dict[str, Any]],
    notes: str = "",
    actor: str = "agent",
) -> dict[str, Any]:
    """Create and transmit a purchase order to a supplier via the configured connector."""
    total_cost, normalized_items = preview_purchase_order_total(db, tenant, supplier_name, items)
    max_lead = max((int(i.get("lead_time_days", 2)) for i in normalized_items), default=2)
    eta = date.today() + timedelta(days=max_lead)

    receipt = connectors.supplier.submit_purchase_order(
        tenant_slug=tenant.slug,
        supplier_name=supplier_name,
        items=normalized_items,
        total_cost=total_cost,
    )

    po = PurchaseOrder(
        tenant_id=tenant.id,
        supplier_name=supplier_name,
        status="submitted",
        items_json=normalized_items,
        total_cost=total_cost,
        expected_delivery_date=eta,
        notes=notes,
        external_reference=receipt.external_id,
        created_by=actor,
    )
    db.add(po)
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="create_supplier_purchase_order",
            domain="inventory",
            details_json={
                "po_id": po.id,
                "supplier_name": supplier_name,
                "total_cost": total_cost,
                "external_reference": receipt.external_id,
                "item_count": len(normalized_items),
            },
        )
    )
    db.flush()
    return {
        "po_id": po.id,
        "supplier_name": supplier_name,
        "status": po.status,
        "total_cost": total_cost,
        "expected_delivery_date": eta.isoformat(),
        "external_reference": receipt.external_id,
        "dispatch_message": receipt.message,
        "items": normalized_items,
    }


def log_inventory_waste(
    db: Session,
    tenant: RestaurantTenant,
    sku: str,
    quantity: float,
    reason: str,
    actor: str = "agent",
) -> dict[str, Any]:
    """Record spoilage/over-prep waste and decrement on-hand stock."""
    if quantity <= 0:
        raise ValueError("Waste quantity must be positive.")
    inv = db.scalar(
        select(InventoryItem).where(
            InventoryItem.tenant_id == tenant.id,
            InventoryItem.sku == sku,
        )
    )
    if inv is None:
        raise ValueError(f"SKU '{sku}' not found for tenant '{tenant.slug}'.")

    previous = inv.on_hand
    inv.on_hand = round(max(0.0, inv.on_hand - quantity), 2)
    cost_impact = round(quantity * inv.unit_cost, 2)

    waste = WasteLog(
        tenant_id=tenant.id,
        inventory_item_id=inv.id,
        item_name=inv.name,
        quantity=quantity,
        unit=inv.unit,
        cost_impact=cost_impact,
        reason=reason,
    )
    db.add(waste)
    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="log_inventory_waste",
            domain="inventory",
            details_json={
                "sku": sku,
                "item_name": inv.name,
                "quantity": quantity,
                "cost_impact": cost_impact,
                "reason": reason,
                "previous_on_hand": previous,
                "new_on_hand": inv.on_hand,
            },
        )
    )
    db.flush()
    return {
        "waste_id": waste.id,
        "sku": sku,
        "item_name": inv.name,
        "quantity_logged": quantity,
        "unit": inv.unit,
        "cost_impact": cost_impact,
        "new_on_hand": inv.on_hand,
        "below_reorder_now": inv.on_hand <= inv.reorder_point,
    }
