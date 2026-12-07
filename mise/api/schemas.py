from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

LLMProviderLiteral = Literal["auto", "demo", "anthropic", "openai", "gemini", "deepseek", "qwen"]


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=160)
    password: str = Field(..., min_length=1, max_length=200)
    expected_role: Literal["founder", "owner"] | None = None
    expected_tenant_slug: str | None = Field(default=None, max_length=64)


class TenantCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    owner_name: str = Field(..., min_length=2, max_length=120)
    owner_email: str = Field(..., min_length=5, max_length=160)
    owner_password: str | None = Field(default=None, min_length=6, max_length=120)
    concept: str = Field(default="現代粵菜小館", max_length=80)
    city: str = Field(default="香港·灣仔", max_length=80)
    seats: int = Field(default=58, ge=8, le=500)
    pos_provider: str = Field(default="eats365_mock")
    target_food_cost_pct: float = Field(default=30.0, ge=10.0, le=55.0)
    target_labor_cost_pct: float = Field(default=28.0, ge=10.0, le=55.0)
    target_prime_cost_pct: float = Field(default=58.0, ge=30.0, le=80.0)
    autonomy_mode: Literal["advisory", "copilot", "autopilot_bounded"] = "copilot"
    auto_approve_po_limit: float = Field(default=2000.0, ge=0.0, le=80000.0)
    monthly_plan_mrr_usd: float = Field(default=1980.0, ge=0.0, le=30000.0)
    seed_demo_data: bool = True


class TenantPolicyUpdateRequest(BaseModel):
    autonomy_mode: Literal["advisory", "copilot", "autopilot_bounded"] | None = None
    auto_approve_po_limit: float | None = Field(default=None, ge=0.0, le=80000.0)
    require_approval_for_guest_comms: bool | None = None
    require_approval_for_overtime: bool | None = None
    target_food_cost_pct: float | None = Field(default=None, ge=10.0, le=55.0)
    target_labor_cost_pct: float | None = Field(default=None, ge=10.0, le=55.0)
    target_prime_cost_pct: float | None = Field(default=None, ge=30.0, le=80.0)
    llm_provider: LLMProviderLiteral | None = None
    monthly_llm_budget_usd: float | None = Field(default=None, ge=10.0, le=8000.0)


class AgentChatRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=4000)
    provider_override: LLMProviderLiteral | None = None


class VoiceTranscribeRequest(BaseModel):
    audio_base64: str = Field(..., min_length=16, max_length=15_000_000)
    mime_type: str = Field(default="audio/webm", max_length=80)
    language: Literal["zh-HK", "zh-CN", "en-US"] = "zh-HK"


class PlaybookRunRequest(BaseModel):
    playbook_id: str


class ApprovalDecisionRequest(BaseModel):
    decided_by: str = Field(default="餐廳老闆", min_length=1, max_length=120)
    note: str = Field(default="", max_length=500)


class FleetPlaybookRequest(BaseModel):
    playbook_id: str
    tenant_slugs: list[str] | None = None


class ShiftCreateRequest(BaseModel):
    shift_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    daypart: Literal["午市", "晚市", "全日"] = "晚市"
    role: str = Field(..., min_length=1, max_length=48)
    start_time: str = Field(default="16:30", pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(default="23:00", pattern=r"^\d{2}:\d{2}$")
    staff_member_id: str | None = None
    notes: str = Field(default="", max_length=300)


class ShiftUpdateRequest(BaseModel):
    staff_member_id: str | None = None
    notes: str | None = Field(default=None, max_length=300)


class StaffCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    role: str = Field(..., min_length=1, max_length=48)
    hourly_rate: float = Field(default=75.0, gt=0.0, le=2000.0)
    max_weekly_hours: float = Field(default=40.0, gt=0.0, le=100.0)
    phone: str = Field(default="", max_length=32)


class StaffUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, min_length=1, max_length=48)
    hourly_rate: float | None = Field(default=None, gt=0.0, le=2000.0)
    max_weekly_hours: float | None = Field(default=None, gt=0.0, le=100.0)
    phone: str | None = Field(default=None, max_length=32)
    active: bool | None = None
