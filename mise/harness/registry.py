from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from mise.domain import analytics, guests, inventory, scheduling


_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset({"default", "additionalProperties", "$schema", "title"})


def _strip_gemini_unsupported_keys(schema: Any) -> Any:
    """Recursively remove JSON Schema keys rejected by Gemini v1beta functionDeclarations."""
    if isinstance(schema, dict):
        return {
            k: _strip_gemini_unsupported_keys(v)
            for k, v in schema.items()
            if k not in _GEMINI_UNSUPPORTED_SCHEMA_KEYS
        }
    if isinstance(schema, list):
        return [_strip_gemini_unsupported_keys(item) for item in schema]
    return schema


@dataclass(frozen=True)
class ToolSpec:
    name: str
    domain: str  # inventory | analytics | scheduling | guests
    description: str
    risk_level: str  # read | low_write | high_impact
    parameters: dict[str, Any]
    handler: Callable[..., dict[str, Any]]

    def sanitize_arguments(self, raw_args: dict[str, Any] | None) -> dict[str, Any]:
        """Drop unexpected keys emitted by real LLMs and normalize blank optional IDs."""
        if not isinstance(raw_args, dict):
            return {}
        allowed = set((self.parameters.get("properties") or {}).keys())
        cleaned: dict[str, Any] = {}
        for k, v in raw_args.items():
            if allowed and k not in allowed:
                continue
            if k in ("staff_member_id", "staff_name") and isinstance(v, str) and not v.strip():
                cleaned[k] = None
            else:
                cleaned[k] = v
        return cleaned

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
            "parameters": _strip_gemini_unsupported_keys(self.parameters),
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
                "Inspect the restaurant's real active staff roster (id, name, role, hourly_rate, current weekly hours, max_weekly_hours), "
                "upcoming 7-day calendar (week_days with ISO dates and Chinese weekdays), all existing shifts (with shift_id), "
                "open gaps or callouts, projected labor spend, and ranked eligible candidates. "
                "ALWAYS call this first before scheduling, reassigning, or removing shifts."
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
            name="add_staff_member",
            domain="scheduling",
            description=(
                "Register a new real employee on this restaurant's active staff roster so they can be assigned to shifts "
                "(both manually and via AI scheduling). Subject to advisory-mode approval guardrail."
            ),
            risk_level="low_write",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Employee full name or display name."},
                    "role": {
                        "type": "string",
                        "description": "Job role (e.g. 樓面侍應, 炒鍋師傅, 大廚 / 總廚, 水吧 / 調酒師, or any custom role like 店長, 收銀員, 洗碗).",
                    },
                    "hourly_rate": {"type": "number", "description": "Hourly wage in HKD (e.g. 75)."},
                    "max_weekly_hours": {"type": "number", "description": "Weekly regular hour cap (default 40)."},
                    "phone": {"type": "string", "description": "WhatsApp or mobile phone number (e.g. +852-9123-4567)."},
                },
                "required": ["name", "role"],
            },
            handler=_wrap_with_actor(scheduling.create_staff_member),
        ),
        ToolSpec(
            name="assign_shift_coverage",
            domain="scheduling",
            description=(
                "Assign a staff member (by staff_member_id or staff_name) to cover an existing open shift or callout "
                "and notify them via WhatsApp/SMS. Requires owner approval if overtime (>40h) is triggered or in advisory mode."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "shift_id": {"type": "string", "description": "Shift ID from get_shift_schedule."},
                    "staff_member_id": {"type": "string", "description": "Staff member ID from get_shift_schedule."},
                    "staff_name": {"type": "string", "description": "Staff member name (if staff_member_id is not known)."},
                    "notes": {"type": "string", "description": "Optional note for shift assignment."},
                },
                "required": ["shift_id"],
            },
            handler=_wrap_full(scheduling.assign_shift_coverage),
        ),
        ToolSpec(
            name="schedule_staff_shift",
            domain="scheduling",
            description=(
                "Create a new staff shift on the weekly roster (assigning a specific real employee by staff_member_id or staff_name, "
                "or creating an open shift if omitted) and notify assigned staff via WhatsApp. "
                "Subject to advisory-mode and overtime (1.5x OT >40h) approval guardrails."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "shift_date": {"type": "string", "description": "Shift date in ISO format YYYY-MM-DD."},
                    "daypart": {
                        "type": "string",
                        "enum": ["午市", "晚市", "全日"],
                        "description": "Service daypart: 午市 (lunch), 晚市 (dinner), or 全日 (full day). Default 晚市.",
                    },
                    "role": {
                        "type": "string",
                        "description": "Staff role (e.g. 樓面侍應, 炒鍋師傅, 大廚 / 總廚, 水吧 / 調酒師, or any custom restaurant role).",
                    },
                    "start_time": {"type": "string", "description": "Shift start time HH:MM (e.g. 11:00 or 16:30)."},
                    "end_time": {"type": "string", "description": "Shift end time HH:MM (e.g. 15:00 or 23:00)."},
                    "staff_member_id": {"type": "string", "description": "Optional staff member ID from get_shift_schedule."},
                    "staff_name": {"type": "string", "description": "Optional staff member name (exact or partial match)."},
                    "notes": {"type": "string", "description": "Optional scheduling note."},
                },
                "required": ["shift_date"],
            },
            handler=_wrap_full(scheduling.schedule_shift_via_agent),
        ),
        ToolSpec(
            name="reassign_staff_shift",
            domain="scheduling",
            description=(
                "Reassign or swap an existing shift to another staff member (by ID or name), or unassign it to open_gap, "
                "updating weekly hours for both staff and notifying the newly assigned staff via WhatsApp. "
                "Subject to advisory-mode and overtime (1.5x OT) approval guardrails."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "shift_id": {"type": "string", "description": "Existing shift ID from get_shift_schedule."},
                    "staff_member_id": {"type": "string", "description": "Optional target staff member ID."},
                    "staff_name": {"type": "string", "description": "Optional target staff member name (exact or fuzzy match)."},
                    "notes": {"type": "string", "description": "Optional updated note for the shift."},
                },
                "required": ["shift_id"],
            },
            handler=_wrap_full(scheduling.reassign_shift_via_agent),
        ),
        ToolSpec(
            name="remove_staff_shift",
            domain="scheduling",
            description=(
                "Cancel and remove an existing shift from the weekly roster and return scheduled weekly hours "
                "to the previously assigned staff member. Subject to advisory-mode approval guardrail."
            ),
            risk_level="high_impact",
            parameters={
                "type": "object",
                "properties": {
                    "shift_id": {"type": "string", "description": "Existing shift ID from get_shift_schedule to remove."},
                },
                "required": ["shift_id"],
            },
            handler=_wrap_with_actor(scheduling.remove_shift_via_agent),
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
