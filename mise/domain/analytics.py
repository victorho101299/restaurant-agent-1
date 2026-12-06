from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mise.models import AuditLog, DailySalesMetric, MenuItem, RestaurantTenant


def analyze_daily_sales_and_pnl(
    db: Session,
    tenant: RestaurantTenant,
    days: int = 7,
) -> dict[str, Any]:
    """Compute POS sales summary, prime cost (food + labor), variances vs targets, and anomalies."""
    days = max(1, min(days, 30))
    rows = list(
        db.scalars(
            select(DailySalesMetric)
            .where(DailySalesMetric.tenant_id == tenant.id)
            .order_by(DailySalesMetric.business_date.desc())
            .limit(days)
        ).all()
    )
    rows.reverse()

    if not rows:
        return {
            "tenant": tenant.name,
            "days_analyzed": 0,
            "summary": {},
            "flags": ["No POS sales data recorded yet."],
            "daily_breakdown": [],
        }

    gross_sales = sum(r.gross_sales for r in rows)
    food_sales = sum(r.food_sales for r in rows)
    bev_sales = sum(r.beverage_sales for r in rows)
    covers = sum(r.covers for r in rows)
    food_cost = sum(r.food_cost for r in rows)
    labor_cost = sum(r.labor_cost for r in rows)
    comps = sum(r.comps_and_voids for r in rows)

    food_cost_pct = round((food_cost / food_sales * 100.0) if food_sales > 0 else 0.0, 2)
    labor_cost_pct = round((labor_cost / gross_sales * 100.0) if gross_sales > 0 else 0.0, 2)
    prime_cost_pct = round(((food_cost + labor_cost) / gross_sales * 100.0) if gross_sales > 0 else 0.0, 2)
    comps_pct = round((comps / gross_sales * 100.0) if gross_sales > 0 else 0.0, 2)
    avg_check = round((gross_sales / covers) if covers > 0 else 0.0, 2)
    bev_mix_pct = round((bev_sales / gross_sales * 100.0) if gross_sales > 0 else 0.0, 2)

    flags: list[str] = []
    if food_cost_pct > tenant.target_food_cost_pct + 1.0:
        diff = round(food_cost_pct - tenant.target_food_cost_pct, 1)
        flags.append(
            f"食材成本率 {food_cost_pct}%，超出目標值 {tenant.target_food_cost_pct}% 達 +{diff} 個百分點"
            f"（本週期約多支出 HK${round(food_sales * diff / 100.0, 0):,.0f}）。"
        )
    if labor_cost_pct > tenant.target_labor_cost_pct + 1.0:
        diff = round(labor_cost_pct - tenant.target_labor_cost_pct, 1)
        flags.append(
            f"人工成本率 {labor_cost_pct}%，超出目標值 {tenant.target_labor_cost_pct}% 達 +{diff} 個百分點。"
        )
    if prime_cost_pct > tenant.target_prime_cost_pct:
        diff = round(prime_cost_pct - tenant.target_prime_cost_pct, 1)
        flags.append(
            f"核心成本率（食材+人工）達 {prime_cost_pct}%，高於紅線 {tenant.target_prime_cost_pct}%（+{diff} 個百分點）。"
        )
    if comps_pct > 2.5:
        flags.append(f"退菜及免單佔比偏高（{comps_pct}%，合計 HK${comps:,.2f}），建議核查樓面送菜與廚房出品。")
    if not flags:
        flags.append("食材成本率、人工成本率及核心成本率均處於健康目標區間。")

    breakdown = [
        {
            "date": r.business_date.isoformat(),
            "gross_sales": round(r.gross_sales, 2),
            "covers": r.covers,
            "avg_check": round(r.gross_sales / r.covers, 2) if r.covers else 0.0,
            "food_cost_pct": round((r.food_cost / r.food_sales * 100.0) if r.food_sales else 0.0, 1),
            "labor_cost_pct": round((r.labor_cost / r.gross_sales * 100.0) if r.gross_sales else 0.0, 1),
            "prime_cost_pct": round(((r.food_cost + r.labor_cost) / r.gross_sales * 100.0) if r.gross_sales else 0.0, 1),
            "comps_and_voids": round(r.comps_and_voids, 2),
            "weather_note": r.weather_note,
        }
        for r in rows
    ]

    return {
        "tenant": tenant.name,
        "days_analyzed": len(rows),
        "window": f"{rows[0].business_date.isoformat()} 至 {rows[-1].business_date.isoformat()}",
        "summary": {
            "gross_sales": round(gross_sales, 2),
            "food_sales": round(food_sales, 2),
            "beverage_sales": round(bev_sales, 2),
            "beverage_mix_pct": bev_mix_pct,
            "total_covers": covers,
            "avg_check": avg_check,
            "food_cost_usd": round(food_cost, 2),
            "labor_cost_usd": round(labor_cost, 2),
            "food_cost_pct": food_cost_pct,
            "labor_cost_pct": labor_cost_pct,
            "prime_cost_pct": prime_cost_pct,
            "comps_and_voids_usd": round(comps, 2),
            "comps_pct": comps_pct,
        },
        "targets": {
            "food_cost_pct": tenant.target_food_cost_pct,
            "labor_cost_pct": tenant.target_labor_cost_pct,
            "prime_cost_pct": tenant.target_prime_cost_pct,
        },
        "flags": flags,
        "daily_breakdown": breakdown,
    }


def analyze_menu_engineering(
    db: Session,
    tenant: RestaurantTenant,
    category: str | None = None,
) -> dict[str, Any]:
    """執行菜式毛利工程矩陣（明星菜、人氣薄利菜、高利潛力菜、滯銷菜式）。"""
    stmt = select(MenuItem).where(MenuItem.tenant_id == tenant.id, MenuItem.active.is_(True))
    if category:
        stmt = stmt.where(MenuItem.category == category)
    items = list(db.scalars(stmt.order_by(MenuItem.weekly_units_sold.desc())).all())

    if not items:
        return {"tenant": tenant.name, "items": [], "benchmarks": {}, "recommendations": []}

    total_units = sum(i.weekly_units_sold for i in items) or 1
    total_cm = sum((i.price - i.recipe_cost) * i.weekly_units_sold for i in items)
    weighted_avg_cm = total_cm / total_units
    popularity_benchmark_pct = (100.0 / len(items)) * 0.70

    analyzed: list[dict[str, Any]] = []
    counts = {"Star": 0, "Plowhorse": 0, "Puzzle": 0, "Dog": 0}
    recommendations: list[str] = []

    for item in items:
        cm = round(item.price - item.recipe_cost, 2)
        food_cost_pct = round((item.recipe_cost / item.price * 100.0) if item.price > 0 else 0.0, 1)
        mix_pct = round((item.weekly_units_sold / total_units) * 100.0, 1)
        high_cm = cm >= weighted_avg_cm
        high_pop = mix_pct >= popularity_benchmark_pct

        if high_cm and high_pop:
            quadrant = "Star"
            action = "明星招牌菜：維持出品水準，置頂於 OpenRice 必食推介及餐牌當眼位置。"
        elif not high_cm and high_pop:
            quadrant = "Plowhorse"
            lift = max(4.0, round((weighted_avg_cm - cm) * 0.5, 0))
            suggested_price = round(item.price + lift, 2)
            action = f"高銷量薄利菜（食材佔比 {food_cost_pct}%）：建議微調售價 +HK${lift:.0f} 至 HK${suggested_price:.0f} 或優化配菜成本。"
            recommendations.append(
                f"人氣薄利菜「{item.name}」（週銷 {item.weekly_units_sold} 份，單份毛利 HK${cm:.2f}）："
                f"建議售價由 HK${item.price:.0f} 調至 HK${suggested_price:.0f}（預計週增毛利 +HK${round((suggested_price - item.price) * item.weekly_units_sold, 0):,.0f}）。"
            )
        elif high_cm and not high_pop:
            quadrant = "Puzzle"
            action = "高毛利潛力菜：建議加入晚市二人套餐，或安排樓面點單時重點推介。"
            recommendations.append(
                f"高利潛力菜「{item.name}」（單份毛利 HK${cm:.2f}，週銷僅 {item.weekly_units_sold} 份）：建議設為套餐主菜或樓面口播推介。"
            )
        else:
            quadrant = "Dog"
            action = "低銷量低毛利菜：建議換季餐牌精簡下架，減低備料棄置損耗。"
            recommendations.append(
                f"滯銷菜式「{item.name}」（單份毛利 HK${cm:.2f}，週銷 {item.weekly_units_sold} 份）：建議淘汰以減少備料報損。"
            )

        counts[quadrant] += 1
        analyzed.append(
            {
                "id": item.id,
                "name": item.name,
                "category": item.category,
                "price": item.price,
                "recipe_cost": item.recipe_cost,
                "food_cost_pct": food_cost_pct,
                "contribution_margin": cm,
                "weekly_units_sold": item.weekly_units_sold,
                "weekly_profit": round(cm * item.weekly_units_sold, 2),
                "popularity_mix_pct": mix_pct,
                "quadrant": quadrant,
                "recommended_action": action,
            }
        )

    return {
        "tenant": tenant.name,
        "benchmarks": {
            "weighted_avg_contribution_margin": round(weighted_avg_cm, 2),
            "popularity_benchmark_pct": round(popularity_benchmark_pct, 1),
            "total_weekly_units": total_units,
            "total_weekly_menu_profit": round(total_cm, 2),
        },
        "quadrant_counts": counts,
        "items": analyzed,
        "recommendations": recommendations[:6],
    }


def update_menu_item_price(
    db: Session,
    tenant: RestaurantTenant,
    item_name: str,
    new_price: float,
    rationale: str = "",
    actor: str = "agent",
) -> dict[str, Any]:
    """Update a menu item's price after approval and compute projected weekly margin lift."""
    if new_price <= 0:
        raise ValueError("Menu price must be positive.")
    item = db.scalar(
        select(MenuItem).where(
            MenuItem.tenant_id == tenant.id,
            MenuItem.name == item_name,
        )
    )
    if item is None:
        raise ValueError(f"Menu item '{item_name}' not found for tenant '{tenant.slug}'.")

    old_price = item.price
    item.price = round(new_price, 2)
    projected_weekly_lift = round((item.price - old_price) * item.weekly_units_sold, 2)

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor=actor,
            action="update_menu_item_price",
            domain="analytics",
            details_json={
                "item_name": item.name,
                "old_price": old_price,
                "new_price": item.price,
                "projected_weekly_lift": projected_weekly_lift,
                "rationale": rationale,
            },
        )
    )
    db.flush()
    return {
        "item_id": item.id,
        "item_name": item.name,
        "old_price": old_price,
        "new_price": item.price,
        "new_food_cost_pct": round((item.recipe_cost / item.price) * 100.0, 1),
        "projected_weekly_margin_lift": projected_weekly_lift,
    }
