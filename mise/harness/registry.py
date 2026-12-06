from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from mise.domain import analytics, guests, inventory, scheduling


@dataclass(frozen=True)
class ToolSpec:
    name: str
    domain: str  # inventory | analytics | scheduling | guests
    description: str
    risk_level: str  # read | low_write | high_impact
    parameters: dict[str, Any]
    handler: Callable[..., dict[str, Any]]

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_anthropic_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }

    def to_gemini_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """Central registry of typed restaurant-domain tools exposed to the agent runtime."""

    def __init__(self, tools: list[ToolSpec]):
        self._tools: dict[str, ToolSpec] = {t.name: t for t in tools}

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def all(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def openai_tools(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values()]

    def anthropic_tools(self) -> list[dict[str, Any]]:
        return [t.to_anthropic_schema() for t in self._tools.values()]

    def gemini_tools(self) -> list[dict[str, Any]]:
        return [t.to_gemini_schema() for t in self._tools.values()]


def _wrap_no_connectors(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    def _inner(*, db, tenant, connectors=None, actor="agent", **kwargs):
        return fn(db=db, tenant=tenant, **kwargs)

    return _inner


def _wrap_with_actor(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    def _inner(*, db, tenant, connectors=None, actor="agent", **kwargs):
        return fn(db=db, tenant=tenant, actor=actor, **kwargs)

    return _inner


def _wrap_full(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    def _inner(*, db, tenant, connectors, actor="agent", **kwargs):
        return fn(db=db, tenant=tenant, connectors=connectors, actor=actor, **kwargs)

    return _inner


def build_default_registry() -> ToolRegistry:
    tools = [
        # --- Domain 1: Inventory & Suppliers ---
        ToolSpec(
            name="get_inventory_status",
            domain="inventory",
            description=(
                "Inspect current inventory levels, below-par reorder alerts, items expiring within 3 days, "
                "recent waste cost, and supplier-grouped reorder recommendations."
            ),
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "low_stock_only": {
                        "type": "boolean",
                        "description": "If true, only return items at or below reorder point.",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional filter: protein, produce, dairy, dry, beverage.",
                    },
                },
            },
            handler=_wrap_no_connectors(inventory.get_inventory_status),
        ),
        ToolSpec(
            name="create_supplier_purchase_order",
            domain="inventory",
            description=(
                "Create and transmit a supplier purchase order for restocking items. "
                "Subject to tenant auto-approve monetary threshold and autonomy policy."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "supplier_name": {"type": "string", "description": "Supplier name matching inventory records."},
                    "items": {
                        "type": "array",
                        "description": "List of SKUs and quantities to order.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "sku": {"type": "string"},
                                "quantity": {"type": "number"},
                            },
                            "required": ["sku", "quantity"],
                        },
                    },
                    "notes": {"type": "string", "description": "Delivery instructions or urgency note."},
                },
                "required": ["supplier_name", "items"],
            },
            handler=_wrap_full(inventory.create_supplier_purchase_order),
        ),
        ToolSpec(
            name="log_inventory_waste",
            domain="inventory",
            description="Log spoilage, over-prep, or quality waste for an inventory SKU and deduct on-hand stock.",
            risk_level="low_write",
            parameters={
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "description": "Inventory SKU code."},
                    "quantity": {"type": "number", "description": "Quantity wasted in item's unit."},
                    "reason": {
                        "type": "string",
                        "description": "Reason: spoilage, over_prep, dropped, quality.",
                    },
                },
                "required": ["sku", "quantity", "reason"],
            },
            handler=_wrap_with_actor(inventory.log_inventory_waste),
        ),
        # --- Domain 2: Daily POS Sales, P&L & Menu Engineering ---
        ToolSpec(
            name="analyze_daily_sales_and_pnl",
            domain="analytics",
            description=(
                "Analyze recent POS gross sales, covers, average check, beverage mix, food cost %, "
                "labor cost %, and prime cost % against restaurant targets."
            ),
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "Number of recent days to analyze (1 to 30, default 7).",
                    },
                },
            },
            handler=_wrap_no_connectors(analytics.analyze_daily_sales_and_pnl),
        ),
        ToolSpec(
            name="analyze_menu_engineering",
            domain="analytics",
            description=(
                "Run Kasavana & Smith menu engineering analysis classifying dishes into Stars, Plowhorses, "
                "Puzzles, and Dogs with contribution margin and repricing opportunities."
            ),
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": "Optional filter: Entree, Starter, Dessert, Beverage.",
                    },
                },
            },
            handler=_wrap_no_connectors(analytics.analyze_menu_engineering),
        ),
        ToolSpec(
            name="update_menu_item_price",
            domain="analytics",
            description="Propose and apply a menu item price update (always requires owner approval).",
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "item_name": {"type": "string", "description": "Exact menu item name."},
                    "new_price": {"type": "number", "description": "New menu price in USD."},
                    "rationale": {"type": "string", "description": "Margin and popularity rationale."},
                },
                "required": ["item_name", "new_price"],
            },
            handler=_wrap_with_actor(analytics.update_menu_item_price),
        ),
        # --- Domain 3: Staff Scheduling & Labor ---
        ToolSpec(
            name="get_shift_schedule",
            domain="scheduling",
            description=(
                "Inspect upcoming staff shifts, open gaps or callouts, projected labor spend, "
                "staff nearing overtime, and ranked eligible candidates for each open shift."
            ),
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Lookahead days (1 to 14, default 7)."},
                },
            },
            handler=_wrap_no_connectors(scheduling.get_shift_schedule),
        ),
        ToolSpec(
            name="assign_shift_coverage",
            domain="scheduling",
            description=(
                "Assign an eligible staff member to cover an open shift or callout and notify them via SMS. "
                "Requires owner approval if overtime is triggered."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "shift_id": {"type": "string", "description": "Shift ID from get_shift_schedule."},
                    "staff_member_id": {"type": "string", "description": "Eligible staff member ID."},
                    "notes": {"type": "string", "description": "Optional note for shift assignment."},
                },
                "required": ["shift_id", "staff_member_id"],
            },
            handler=_wrap_full(scheduling.assign_shift_coverage),
        ),
        # --- Domain 4: Guests, Reviews, Reservations & Outreach ---
        ToolSpec(
            name="get_guest_reviews",
            domain="guests",
            description="Fetch recent Google, Yelp, and OpenTable reviews, average rating, and unanswered queue.",
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "unanswered_only": {"type": "boolean", "description": "Return only unanswered reviews."},
                    "max_rating": {"type": "integer", "description": "Optional max star rating filter (1-5)."},
                },
            },
            handler=_wrap_no_connectors(guests.get_guest_reviews),
        ),
        ToolSpec(
            name="get_reservations_overview",
            domain="guests",
            description="Inspect reservation book, total covers, turn utilization, and VIP dietary notes.",
            risk_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "target_date": {"type": "string", "description": "ISO date YYYY-MM-DD (defaults to today)."},
                },
            },
            handler=_wrap_no_connectors(guests.get_reservations_overview),
        ),
        ToolSpec(
            name="publish_review_reply",
            domain="guests",
            description=(
                "Draft and publish a hospitality-grade reply to a guest review. "
                "Gated by owner approval for negative/mixed reviews or when guest comms approval is enabled."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "review_id": {"type": "string", "description": "Review ID from get_guest_reviews."},
                    "reply_text": {"type": "string", "description": "Warm, specific owner response."},
                },
                "required": ["review_id", "reply_text"],
            },
            handler=_wrap_full(guests.publish_review_reply),
        ),
        ToolSpec(
            name="launch_guest_outreach_campaign",
            domain="guests",
            description="Propose and send a targeted guest email/SMS campaign (always requires owner approval).",
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "segment": {"type": "string", "description": "Target segment e.g. lapsed_vips_30d, weekday_regulars."},
                    "channel": {"type": "string", "description": "email or sms"},
                    "message_body": {"type": "string"},
                    "estimated_recipients": {"type": "integer"},
                },
                "required": ["title", "segment", "channel", "message_body"],
            },
            handler=_wrap_full(guests.launch_guest_outreach_campaign),
        ),
    ]
    return ToolRegistry(tools)
