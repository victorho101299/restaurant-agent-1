from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class DispatchReceipt:
    provider: str
    external_id: str
    status: str
    message: str


class SupplierConnector(Protocol):
    """香港供應鏈叫貨協議（原型模擬下單，擴展可無縫對接大昌行、本地批發 WhatsApp/電郵 EDI 落單）。"""

    def submit_purchase_order(
        self, tenant_slug: str, supplier_name: str, items: list[dict[str, Any]], total_cost: float
    ) -> DispatchReceipt: ...


class MessagingConnector(Protocol):
    """香港食評與熟客觸達協議（擴展可對接 OpenRice、Google 商家、WhatsApp Business API 及員工排班群組）。"""

    def publish_review_reply(
        self, tenant_slug: str, platform: str, review_id: str, reply_text: str
    ) -> DispatchReceipt: ...

    def send_campaign(
        self, tenant_slug: str, channel: str, segment: str, title: str, body: str, recipients: int
    ) -> DispatchReceipt: ...

    def notify_staff_shift(
        self, tenant_slug: str, staff_name: str, phone: str, shift_summary: str
    ) -> DispatchReceipt: ...


class LocalSimulatedSupplierConnector:
    """香港餐飲供應商落單模擬通道（模擬大昌行/海鮮批發/果欄採購單回執）。"""

    def submit_purchase_order(
        self, tenant_slug: str, supplier_name: str, items: list[dict[str, Any]], total_cost: float
    ) -> DispatchReceipt:
        ext_id = f"PO-HK-{tenant_slug[:5].upper()}-{uuid.uuid4().hex[:5].upper()}"
        return DispatchReceipt(
            provider="hk_scm_sim",
            external_id=ext_id,
            status="transmitted",
            message=f"採購單 {ext_id} 已發送至「{supplier_name}」（共 {len(items)} 項食材，合計 HK${total_cost:,.2f}）。",
        )


class LocalSimulatedMessagingConnector:
    """香港食評及 WhatsApp Business 熟客推送模擬通道。"""

    def publish_review_reply(
        self, tenant_slug: str, platform: str, review_id: str, reply_text: str
    ) -> DispatchReceipt:
        ext_id = f"OR-REP-{uuid.uuid4().hex[:6].upper()}"
        return DispatchReceipt(
            provider=f"{platform}_sim",
            external_id=ext_id,
            status="published",
            message=f"已於「{platform}」公開發佈餐廳回覆（回執編號：{ext_id}）。",
        )

    def send_campaign(
        self, tenant_slug: str, channel: str, segment: str, title: str, body: str, recipients: int
    ) -> DispatchReceipt:
        ext_id = f"WA-MSG-{uuid.uuid4().hex[:6].upper()}"
        return DispatchReceipt(
            provider=f"{channel}_sim",
            external_id=ext_id,
            status="queued",
            message=f"已透過「{channel}」向【{segment}】分群 {recipients} 位熟客發送推廣「{title}」（任務號：{ext_id}）。",
        )

    def notify_staff_shift(
        self, tenant_slug: str, staff_name: str, phone: str, shift_summary: str
    ) -> DispatchReceipt:
        ext_id = f"WA-SHF-{uuid.uuid4().hex[:6].upper()}"
        return DispatchReceipt(
            provider="whatsapp_staff_sim",
            external_id=ext_id,
            status="sent",
            message=f"已透過 WhatsApp 通知 {staff_name}（{phone}）補位更表：{shift_summary}。",
        )


@dataclass
class ConnectorBundle:
    supplier: SupplierConnector
    messaging: MessagingConnector


def get_default_connectors() -> ConnectorBundle:
    return ConnectorBundle(
        supplier=LocalSimulatedSupplierConnector(),
        messaging=LocalSimulatedMessagingConnector(),
    )
