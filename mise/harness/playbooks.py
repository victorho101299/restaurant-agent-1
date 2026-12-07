from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from mise.harness.runtime import AgentRuntime
from mise.models import AgentRun, RestaurantTenant


@dataclass(frozen=True)
class PlaybookSpec:
    id: str
    name: str
    schedule_cron: str
    domain: str
    description: str
    prompt: str


PLAYBOOKS: dict[str, PlaybookSpec] = {
    "morning_prep_brief": PlaybookSpec(
        id="morning_prep_brief",
        name="開市備貨與更表簡報",
        schedule_cron="0 9 * * *",
        domain="operations",
        description="盤點低於安全線食材與72小時臨期鮮貨、核對今晚 inline 訂座 VIP 忌口及缺人更期，自動起草叫貨單與補位建議。",
        prompt=(
            "請執行【開市備貨與更表簡報】：檢查低於補貨線的庫存及72小時臨期食材，核對今日訂座檯數與 VIP 忌口，"
            "排查近期請假或欠人更期，並自動起草最高優先級供應商採購單及為所有可補位缺口安排最低加班成本員工補位。"
        ),
    ),
    "nightly_closeout_pnl": PlaybookSpec(
        id="nightly_closeout_pnl",
        name="收市埋數與核心成本覆盤",
        schedule_cron="30 23 * * *",
        domain="analytics",
        description="覆盤近7日 POS 營業額、人均消費、食材／人工核心成本率偏差、退菜免單及食材報損金額。",
        prompt=(
            "請執行【收市埋數與核心成本覆盤】：分析近7日收銀營業額、食材成本率、人工成本率及核心成本率與餐廳目標的偏差，"
            "統計近期報損及退菜免單金額，指出明日最需要優先止血的利潤漏洞。"
        ),
    ),
    "weekly_menu_engineering": PlaybookSpec(
        id="weekly_menu_engineering",
        name="每週餐牌毛利矩陣優化",
        schedule_cron="0 11 * * 1",
        domain="analytics",
        description="按銷量與單份毛利劃分明星菜、人氣薄利菜、高利潛力菜及滯銷菜式，為人氣薄利菜提出微調售價方案。",
        prompt=(
            "請執行【每週餐牌毛利矩陣優化】：分析現有菜式的明星菜、人氣薄利菜、高利潛力菜及滯銷菜分佈，"
            "並為銷量最高的人氣薄利菜提出合理的微調售價建議送入審批隊列。"
        ),
    ),
    "guest_reputation_sweep": PlaybookSpec(
        id="guest_reputation_sweep",
        name="OpenRice / Google 口碑巡檢",
        schedule_cron="0 15 * * *",
        domain="guests",
        description="掃描 OpenRice 開飯喇、Google 地圖及 Instagram 未回覆食評，為中差評起草得體餐廳回覆送審，並核對今晚 VIP 留檯。",
        prompt=(
            "請執行【口碑與 VIP 巡檢】：檢查 OpenRice、Google 地圖近期食評及今日訂座情況，"
            "為最高優先級的未回覆食評起草真誠得體的餐廳回覆並提交老闆審批。"
        ),
    ),
}


class PlaybookRunner(Protocol):
    """定時劇本調度協議：10-25 間餐廳階段採用進程內調度，規模化後可平滑切換至 Celery/ARQ/Temporal。"""

    def execute(self, db: Session, tenant: RestaurantTenant, playbook_id: str) -> AgentRun: ...


class InProcessPlaybookRunner:
    def __init__(self, runtime: AgentRuntime):
        self.runtime = runtime

    def execute(self, db: Session, tenant: RestaurantTenant, playbook_id: str) -> AgentRun:
        pb = PLAYBOOKS.get(playbook_id)
        if pb is None:
            raise ValueError(f"未知劇本 '{playbook_id}'，可選：{', '.join(PLAYBOOKS)}")
        return self.runtime.run(
            db=db,
            tenant=tenant,
            prompt=pb.prompt,
            trigger_type="playbook",
            playbook_name=pb.id,
        )
