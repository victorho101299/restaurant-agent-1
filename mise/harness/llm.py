from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from mise.config import Settings
from mise.harness.registry import ToolRegistry


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = "unknown"
    provider: str = "demo"
    estimated_cost_usd: float = 0.0  # 單位：港幣 (HK$)


class LLMAdapter(Protocol):
    provider_name: str
    model_name: str

    def complete(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        registry: ToolRegistry,
    ) -> LLMResponse: ...


def _estimate_cost_hkd(provider: str, in_tok: int, out_tok: int) -> float:
    # 每百萬 Token 的港幣估算單價 (HK$)，用於一人公司單店 SaaS 毛利核算
    rates = {
        "anthropic": (23.4, 117.0),
        "openai": (1.2, 4.7),
        "gemini": (1.2, 4.7),
        "deepseek": (2.2, 8.8),
        "qwen": (2.6, 7.8),
        "demo": (1.8, 5.4),
    }
    in_rate, out_rate = rates.get(provider, (3.2, 9.6))
    return round((in_tok / 1_000_000) * in_rate + (out_tok / 1_000_000) * out_rate, 6)


class OpenAICompatibleAdapter:
    """支援 OpenAI、DeepSeek、通義千問 (Qwen) 等 OpenAI 兼容工具調用介面。"""

    def __init__(
        self,
        api_key: str,
        model: str,
        provider_name: str = "openai",
        base_url: str = "https://api.openai.com/v1/chat/completions",
    ):
        self.api_key = api_key
        self.model_name = model
        self.provider_name = provider_name
        self.base_url = base_url

    def complete(
        self, system_prompt: str, messages: list[dict[str, Any]], registry: ToolRegistry
    ) -> LLMResponse:
        oai_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            if msg["role"] == "tool":
                oai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg["tool_call_id"],
                        "content": json.dumps(msg["content"], ensure_ascii=False),
                    }
                )
            elif msg["role"] == "assistant" and msg.get("tool_calls"):
                oai_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": [
                            {
                                "id": tc["id"],
                                "type": "function",
                                "function": {
                                    "name": tc["name"],
                                    "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                                },
                            }
                            for tc in msg["tool_calls"]
                        ],
                    }
                )
            else:
                oai_messages.append({"role": msg["role"], "content": str(msg.get("content", ""))})

        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model_name,
                    "messages": oai_messages,
                    "tools": registry.openai_tools(),
                    "tool_choice": "auto",
                    "temperature": 0.2,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        choice = data["choices"][0]["message"]
        calls = []
        for tc in choice.get("tool_calls") or []:
            raw_args = tc["function"].get("arguments") or "{}"
            parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            calls.append(ToolCallRequest(id=tc["id"], name=tc["function"]["name"], arguments=parsed_args))

        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        return LLMResponse(
            content=choice.get("content") or "",
            tool_calls=calls,
            input_tokens=in_tok,
            output_tokens=out_tok,
            model=self.model_name,
            provider=self.provider_name,
            estimated_cost_usd=_estimate_cost_hkd(self.provider_name, in_tok, out_tok),
        )


class AnthropicAdapter:
    def __init__(self, api_key: str, model: str = "claude-3-5-sonnet-latest"):
        self.api_key = api_key
        self.model_name = model
        self.provider_name = "anthropic"

    def complete(
        self, system_prompt: str, messages: list[dict[str, Any]], registry: ToolRegistry
    ) -> LLMResponse:
        anth_messages: list[dict[str, Any]] = []
        for msg in messages:
            if msg["role"] == "tool":
                anth_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg["tool_call_id"],
                                "content": json.dumps(msg["content"], ensure_ascii=False),
                            }
                        ],
                    }
                )
            elif msg["role"] == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"type": "text", "text": msg["content"]})
                for tc in msg["tool_calls"]:
                    blocks.append(
                        {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]}
                    )
                anth_messages.append({"role": "assistant", "content": blocks})
            else:
                anth_messages.append({"role": msg["role"], "content": str(msg.get("content", ""))})

        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                },
                json={
                    "model": self.model_name,
                    "max_tokens": 1400,
                    "system": system_prompt,
                    "tools": registry.anthropic_tools(),
                    "messages": anth_messages,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        text_parts: list[str] = []
        calls: list[ToolCallRequest] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCallRequest(
                        id=block["id"],
                        name=block["name"],
                        arguments=block.get("input") or {},
                    )
                )

        usage = data.get("usage") or {}
        in_tok = int(usage.get("input_tokens", 0))
        out_tok = int(usage.get("output_tokens", 0))
        return LLMResponse(
            content="\n".join(text_parts).strip(),
            tool_calls=calls,
            input_tokens=in_tok,
            output_tokens=out_tok,
            model=self.model_name,
            provider=self.provider_name,
            estimated_cost_usd=_estimate_cost_hkd("anthropic", in_tok, out_tok),
        )


class GeminiAdapter:
    def __init__(self, api_key: str, model: str = "gemini-2.5-flash"):
        self.api_key = api_key
        self.model_name = model
        self.provider_name = "gemini"

    def complete(
        self, system_prompt: str, messages: list[dict[str, Any]], registry: ToolRegistry
    ) -> LLMResponse:
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if msg["role"] == "tool":
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": msg["tool_name"],
                                    "response": {"result": msg["content"]},
                                }
                            }
                        ],
                    }
                )
            elif msg["role"] == "assistant" and msg.get("tool_calls"):
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": msg["content"]})
                for tc in msg["tool_calls"]:
                    parts.append({"functionCall": {"name": tc["name"], "args": tc["arguments"]}})
                contents.append({"role": "model", "parts": parts})
            else:
                role = "model" if msg["role"] == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": str(msg.get("content", ""))}]})

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                url,
                params={"key": self.api_key},
                json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": contents,
                    "tools": [{"functionDeclarations": registry.gemini_tools()}],
                },
            )
            resp.raise_for_status()
            data = resp.json()

        cand = (data.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text_parts: list[str] = []
        calls: list[ToolCallRequest] = []
        for p in parts:
            if "text" in p:
                text_parts.append(p["text"])
            elif "functionCall" in p:
                fc = p["functionCall"]
                calls.append(
                    ToolCallRequest(
                        id=f"gem_{uuid.uuid4().hex[:8]}",
                        name=fc["name"],
                        arguments=fc.get("args") or {},
                    )
                )

        meta = data.get("usageMetadata") or {}
        in_tok = int(meta.get("promptTokenCount", 0))
        out_tok = int(meta.get("candidatesTokenCount", 0))
        return LLMResponse(
            content="\n".join(text_parts).strip(),
            tool_calls=calls,
            input_tokens=in_tok,
            output_tokens=out_tok,
            model=self.model_name,
            provider=self.provider_name,
            estimated_cost_usd=_estimate_cost_hkd("gemini", in_tok, out_tok),
        )


class DemoSimulationAdapter:
    """零密鑰香港繁體多步推理引擎：完整執行實時資料庫查詢、風控護欄與審批隊列。"""

    provider_name = "demo"
    model_name = "beishan-hk-sim-v1"

    def complete(
        self, system_prompt: str, messages: list[dict[str, Any]], registry: ToolRegistry
    ) -> LLMResponse:
        user_prompt = ""
        for m in messages:
            if m["role"] == "user":
                user_prompt = str(m.get("content", ""))
                break
        prompt_l = user_prompt.lower()

        tool_results: dict[str, list[dict[str, Any]]] = {}
        called_names: set[str] = set()
        for m in messages:
            if m["role"] == "tool":
                tname = str(m.get("tool_name", ""))
                called_names.add(tname)
                tool_results.setdefault(tname, []).append(m.get("content") or {})

        in_tok = max(360, len(system_prompt) // 3 + sum(len(str(m)) // 4 for m in messages))

        # --- Phase 1: 繁體／簡體／英文意圖識別 ---
        want_inventory = any(
            k in prompt_l
            for k in (
                "庫存", "備貨", "補貨", "叫貨", "採購", "臨期", "報損", "棄置", "食材", "供應商", "開市", "簡報", "盤點",
                "库存", "采购", "盘点", "inventory", "par", "stock", "order", "po", "supplier", "waste", "morning", "prep", "brief",
            )
        )
        want_sales = any(
            k in prompt_l
            for k in (
                "營業額", "生意", "毛利", "成本", "埋數", "收市", "覆盤", "客單", "人均", "退菜", "簡報", "核心成本",
                "营收", "复盘", "sales", "pnl", "p&l", "prime", "cost", "margin", "profit", "closeout", "nightly", "brief",
            )
        )
        want_menu = any(
            k in prompt_l
            for k in (
                "菜式", "餐牌", "菜單", "矩陣", "調價", "加價", "人氣", "明星菜", "滯銷", "定價",
                "菜品", "菜单", "调价", "menu", "reprice", "price", "plowhorse", "star", "engineering", "dish",
            )
        )
        want_shifts = any(
            k in prompt_l
            for k in (
                "更表", "排班", "編更", "補位", "頂班", "請假", "欠人", "缺崗", "人工", "加班", "補鐘", "員工", "開市", "簡報",
                "顶班", "请假", "shift", "schedule", "labor", "staff", "callout", "cover", "overtime", "ot", "morning", "prep", "brief",
            )
        )
        want_reviews = any(
            k in prompt_l
            for k in (
                "食評", "評價", "openrice", "開飯喇", "google", "口碑", "差評", "回覆", "巡檢", "簡報",
                "评价", "回复", "review", "reputation", "guest", "reply", "feedback", "brief",
            )
        )
        want_reservations = any(
            k in prompt_l
            for k in (
                "訂座", "留檯", "inline", "vip", "包廂", "忌口", "whatsapp", "熟客", "推廣", "優惠", "回頭", "開市", "口碑",
                "预订", "私域", "reservation", "cover", "morning", "prep", "guest", "outreach", "campaign", "win back",
            )
        )

        if not any([want_inventory, want_sales, want_menu, want_shifts, want_reviews, want_reservations]):
            want_inventory = want_sales = want_shifts = want_reviews = True

        phase1_calls: list[ToolCallRequest] = []
        if want_inventory and "get_inventory_status" not in called_names:
            phase1_calls.append(ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="get_inventory_status", arguments={}))
        if want_sales and "analyze_daily_sales_and_pnl" not in called_names:
            days = 14 if ("14" in prompt_l or "兩週" in prompt_l or "两周" in prompt_l) else 7
            phase1_calls.append(
                ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="analyze_daily_sales_and_pnl", arguments={"days": days})
            )
        if want_menu and "analyze_menu_engineering" not in called_names:
            phase1_calls.append(ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="analyze_menu_engineering", arguments={}))
        if want_shifts and "get_shift_schedule" not in called_names:
            phase1_calls.append(
                ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="get_shift_schedule", arguments={"days": 7})
            )
        if want_reviews and "get_guest_reviews" not in called_names:
            phase1_calls.append(
                ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="get_guest_reviews", arguments={"unanswered_only": False})
            )
        if want_reservations and "get_reservations_overview" not in called_names:
            phase1_calls.append(
                ToolCallRequest(id=f"tc_{uuid.uuid4().hex[:8]}", name="get_reservations_overview", arguments={})
            )

        if phase1_calls:
            out_tok = 90 * len(phase1_calls)
            return LLMResponse(
                content="正在查閱餐廳實時 POS、庫存、更表及食評資料…",
                tool_calls=phase1_calls,
                input_tokens=in_tok,
                output_tokens=out_tok,
                model=self.model_name,
                provider=self.provider_name,
                estimated_cost_usd=_estimate_cost_hkd("demo", in_tok, out_tok),
            )

        # --- Phase 2: 根據實時資料庫結果提出受護欄監管的可執行動作 ---
        action_intent = any(
            k in prompt_l
            for k in (
                "採購", "叫貨", "補貨", "落單", "起草", "補位", "安排", "回覆", "調價", "加價", "whatsapp",
                "推廣", "優惠", "回頭", "開市", "簡報", "巡檢", "優化", "處理", "建議",
                "采购", "顶班", "回复", "调价", "活动",
                "order", "po", "restock", "draft", "create", "cover", "assign", "reply",
                "respond", "reprice", "price", "campaign", "outreach", "brief", "prep",
                "sweep", "optimize", "reputation", "engineering", "win back",
            )
        )
        phase2_calls: list[ToolCallRequest] = []

        if action_intent:
            # 1) 為最高補貨金額供應商起草採購單
            if (
                "get_inventory_status" in tool_results
                and "create_supplier_purchase_order" not in called_names
                and any(k in prompt_l for k in ("採購", "叫貨", "補貨", "落單", "備貨", "開市", "簡報", "庫存", "采购", "库存", "order", "po", "restock", "inventory", "prep", "morning", "brief"))
            ):
                inv_data = tool_results["get_inventory_status"][-1]
                suggested_pos = inv_data.get("suggested_purchase_orders") or []
                if suggested_pos:
                    top_po = max(suggested_pos, key=lambda p: p.get("estimated_total", 0))
                    po_items = [
                        {"sku": it["sku"], "quantity": it["quantity"]}
                        for it in top_po.get("items", [])
                        if it.get("quantity", 0) > 0
                    ]
                    if po_items:
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="create_supplier_purchase_order",
                                arguments={
                                    "supplier_name": top_po["supplier_name"],
                                    "items": po_items,
                                    "notes": "根據開市低庫存預警自動起草，請安排明早 8:30 前送貨到店。",
                                },
                            )
                        )

            # 2) 為首個請假／缺人更期安排最低加班成本員工補位
            if (
                "get_shift_schedule" in tool_results
                and "assign_shift_coverage" not in called_names
                and any(k in prompt_l for k in ("更表", "排班", "編更", "補位", "頂班", "請假", "欠人", "開市", "備貨", "簡報", "顶班", "shift", "schedule", "cover", "callout", "morning", "prep", "brief"))
            ):
                sched_data = tool_results["get_shift_schedule"][-1]
                gaps = sched_data.get("open_gaps") or []
                for gap in gaps[:1]:
                    cands = gap.get("eligible_candidates") or []
                    if cands:
                        best = cands[0]
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="assign_shift_coverage",
                                arguments={
                                    "shift_id": gap["shift_id"],
                                    "staff_member_id": best["staff_member_id"],
                                    "notes": f"備膳智腦按最低 OT 加班成本推薦（預計加班 {best['overtime_hours_triggered']}h）。",
                                },
                            )
                        )

            # 3) 為最高優先級未回覆食評起草公開回覆
            if (
                "get_guest_reviews" in tool_results
                and "publish_review_reply" not in called_names
                and any(k in prompt_l for k in ("食評", "評價", "openrice", "開飯喇", "google", "差評", "口碑", "回覆", "巡檢", "评价", "回复", "review", "reputation", "reply", "respond", "sweep"))
            ):
                rev_data = tool_results["get_guest_reviews"][-1]
                unanswered = [r for r in (rev_data.get("reviews") or []) if r.get("reply_status") == "unanswered"]
                unanswered.sort(key=lambda r: r.get("rating", 5))
                if unanswered:
                    target = unanswered[0]
                    if target["rating"] <= 3:
                        draft = (
                            f"{target['author_name']}您好，非常感謝您的寶貴意見。晚市繁忙時段未能為您提供順暢的出菜及樓面服務，"
                            f"我們深感抱歉。店經理與大廚已即時檢討出餐節奏及週末人手安排，歡迎您下次光臨前透過 WhatsApp 聯絡我們，"
                            f"讓我們親自為您安排並送上更滿意的用餐體驗。"
                        )
                    else:
                        draft = (
                            f"多謝 {target['author_name']} 的暖心好評與支持！好開心您喜歡我們的招牌菜式及樓面服務，"
                            f"全體廚房及樓面團隊都大受鼓舞，期待好快再見到您返嚟聚餐！"
                        )
                    phase2_calls.append(
                        ToolCallRequest(
                            id=f"tc_{uuid.uuid4().hex[:8]}",
                            name="publish_review_reply",
                            arguments={"review_id": target["review_id"], "reply_text": draft},
                        )
                    )

            # 4) 為銷量最高的人氣薄利菜提出微調售價方案
            if (
                "analyze_menu_engineering" in tool_results
                and "update_menu_item_price" not in called_names
                and any(k in prompt_l for k in ("菜式", "餐牌", "菜單", "矩陣", "調價", "加價", "人氣", "優化", "菜品", "调价", "menu", "reprice", "price", "engineering", "plowhorse", "optimize"))
            ):
                menu_data = tool_results["analyze_menu_engineering"][-1]
                plowhorses = [i for i in (menu_data.get("items") or []) if i.get("quadrant") == "Plowhorse"]
                if plowhorses:
                    target_dish = plowhorses[0]
                    new_price = round(float(target_dish["price"]) + 6.0, 2)
                    phase2_calls.append(
                        ToolCallRequest(
                            id=f"tc_{uuid.uuid4().hex[:8]}",
                            name="update_menu_item_price",
                            arguments={
                                "item_name": target_dish["name"],
                                "new_price": new_price,
                                "rationale": (
                                    f"人氣薄利菜（週銷 {target_dish['weekly_units_sold']} 份，食材佔比 {target_dish['food_cost_pct']}%），"
                                    f"微調 +HK$6 可顯著提升餐廳整體毛利率。"
                                ),
                            },
                        )
                    )

            # 5) WhatsApp Business 熟客推廣（強制進入審批）
            if (
                "launch_guest_outreach_campaign" not in called_names
                and any(k in prompt_l for k in ("whatsapp", "熟客", "推廣", "優惠", "回頭", "淡季", "沉睡", "私域", "活动", "outreach", "campaign", "promo", "lapsed", "win back"))
            ):
                phase2_calls.append(
                    ToolCallRequest(
                        id=f"tc_{uuid.uuid4().hex[:8]}",
                        name="launch_guest_outreach_campaign",
                        arguments={
                            "title": "星期二／三晚市熟客限定 · 招牌前菜免費送",
                            "segment": "近30日未回訪 VIP 熟客",
                            "channel": "WhatsApp Business",
                            "message_body": (
                                "好耐無見！本星期二及星期三晚市憑此 WhatsApp 訊息惠顧堂食，即免費獲贈主廚精選前菜一客，"
                                "直接回覆本訊息即可為您優先留檯！"
                            ),
                            "estimated_recipients": 142,
                        },
                    )
                )

        if phase2_calls:
            out_tok = 110 * len(phase2_calls)
            return LLMResponse(
                content="已根據實時營運數據生成可行方案，現正提交餐廳風控護欄審核…",
                tool_calls=phase2_calls,
                input_tokens=in_tok,
                output_tokens=out_tok,
                model=self.model_name,
                provider=self.provider_name,
                estimated_cost_usd=_estimate_cost_hkd("demo", in_tok, out_tok),
            )

        # --- Phase 3: 輸出結構化香港繁體營運簡報 ---
        sections: list[str] = []

        if "analyze_daily_sales_and_pnl" in tool_results:
            pnl = tool_results["analyze_daily_sales_and_pnl"][-1]
            s = pnl.get("summary") or {}
            t = pnl.get("targets") or {}
            flags = "\n".join(f"- {f}" for f in (pnl.get("flags") or []))
            sections.append(
                f"### 營業額與核心成本覆盤（近 {pnl.get('days_analyzed', 0)} 日：{pnl.get('window', '')}）\n"
                f"- **累計營業額**：HK${s.get('gross_sales', 0):,.2f} · 接待 **{s.get('total_covers', 0)} 人次** "
                f"（人均消費 **HK${s.get('avg_check', 0):.2f}**，飲品／酒水佔比 **{s.get('beverage_mix_pct', 0)}%**）\n"
                f"- **食材成本率**：{s.get('food_cost_pct', 0)}%（目標 {t.get('food_cost_pct', 0)}%） · "
                f"**人工成本率**：{s.get('labor_cost_pct', 0)}%（目標 {t.get('labor_cost_pct', 0)}%） · "
                f"**核心成本率**：**{s.get('prime_cost_pct', 0)}%**（紅線 ≤{t.get('prime_cost_pct', 0)}%）\n"
                f"{flags}"
            )

        if "get_inventory_status" in tool_results:
            inv = tool_results["get_inventory_status"][-1]
            exp_txt = (
                "、".join(f"{e['name']}（餘 {e['on_hand']}{e['unit']}，{e['expires_on']}到期）" for e in inv.get("expiring_soon", []))
                or "未來72小時無臨期食材"
            )
            sections.append(
                f"### 庫存盤點與供應商叫貨\n"
                f"- **低於補貨安全線**：共 {inv.get('below_reorder_count', 0)} / {inv.get('total_skus', 0)} 項 SKU "
                f"（現存總貨值：HK${inv.get('total_inventory_value', 0):,.2f}）\n"
                f"- **72小時臨期預警**：{exp_txt}\n"
                f"- **近期登記報損**：HK${inv.get('recent_waste_cost_usd', 0):,.2f}"
            )

        if "analyze_menu_engineering" in tool_results:
            me = tool_results["analyze_menu_engineering"][-1]
            qc = me.get("quadrant_counts") or {}
            bm = me.get("benchmarks") or {}
            recs = "\n".join(f"- {r}" for r in (me.get("recommendations") or [])[:4])
            sections.append(
                f"### 餐牌毛利工程矩陣\n"
                f"- **菜式分佈**：明星菜 {qc.get('Star', 0)} 款 · 人氣薄利菜 {qc.get('Plowhorse', 0)} 款 · "
                f"高利潛力菜 {qc.get('Puzzle', 0)} 款 · 滯銷菜式 {qc.get('Dog', 0)} 款 "
                f"（加權平均單份毛利：**HK${bm.get('weighted_avg_contribution_margin', 0):.2f}**）\n"
                f"{recs}"
            )

        if "get_shift_schedule" in tool_results:
            sc = tool_results["get_shift_schedule"][-1]
            ot_names = "、".join(s["name"] for s in (sc.get("near_overtime_staff") or [])) or "暫無臨近加班員工"
            sections.append(
                f"### 更表編排與人工預警\n"
                f"- **待補缺人 / 請假更期**：未來 {sc.get('total_shifts', 0)} 更中存在 **{sc.get('open_gaps_count', 0)}** 個缺口\n"
                f"- **已編更預計人工**：HK${sc.get('projected_labor_cost_usd', 0):,.2f}\n"
                f"- **臨近 40h 加班紅線**：{ot_names}"
            )

        if "get_guest_reviews" in tool_results or "get_reservations_overview" in tool_results:
            lines = ["### 訂座留檯與 OpenRice / Google 口碑"]
            if "get_reservations_overview" in tool_results:
                res = tool_results["get_reservations_overview"][-1]
                vips = [r["guest_name"] for r in (res.get("reservations") or []) if r.get("vip_flag")]
                lines.append(
                    f"- **今日訂座（{res.get('date')}）**：已確認 {res.get('confirmed_parties', 0)} 檯共 **{res.get('total_covers', 0)} 位** "
                    f"（按兩輪翻檯估算入座率 {res.get('estimated_turn_utilization_pct', 0)}%）"
                    + (f" · **重點 VIP**：{'、'.join(vips)}" if vips else "")
                )
            if "get_guest_reviews" in tool_results:
                rev = tool_results["get_guest_reviews"][-1]
                lines.append(
                    f"- **網上食評**：綜合評分 **{rev.get('average_rating', 0)}★**（共 {rev.get('total_reviews', 0)} 則，"
                    f"未回覆 {rev.get('unanswered_count', 0)} 則，當中優先處理中差評 {rev.get('negative_unanswered_count', 0)} 則）"
                )
            sections.append("\n".join(lines))

        action_lines: list[str] = []
        for write_tool in (
            "create_supplier_purchase_order",
            "assign_shift_coverage",
            "publish_review_reply",
            "update_menu_item_price",
            "launch_guest_outreach_campaign",
            "log_inventory_waste",
        ):
            for res in tool_results.get(write_tool, []):
                if res.get("status") == "pending_approval":
                    action_lines.append(
                        f"- **【已送入待批核】** {res.get('title')} —— _{res.get('policy_reason')}_（編號：`{res.get('approval_id')}`）"
                    )
                elif "error" in res:
                    action_lines.append(f"- **【攔截／異常】** `{write_tool}`：{res['error']}")
                else:
                    msg = res.get("dispatch_message") or res.get("notification") or f"已自動執行 `{write_tool}`。"
                    action_lines.append(f"- **【已自動執行】** {msg}")

        if action_lines:
            sections.append("### 執行動作與老闆審批隊列\n" + "\n".join(action_lines))

        final_text = "\n\n".join(sections) if sections else "餐廳營運巡檢已完成，暫無異常波動。"
        out_tok = max(160, len(final_text) // 2)
        return LLMResponse(
            content=final_text,
            tool_calls=[],
            input_tokens=in_tok,
            output_tokens=out_tok,
            model=self.model_name,
            provider=self.provider_name,
            estimated_cost_usd=_estimate_cost_hkd("demo", in_tok, out_tok),
        )


def build_llm_adapter(settings: Settings, provider_override: str | None = None) -> LLMAdapter:
    provider = settings.resolve_provider(provider_override)
    if provider == "anthropic" and settings.anthropic_api_key:
        return AnthropicAdapter(api_key=settings.anthropic_api_key, model=settings.anthropic_model)
    if provider == "openai" and settings.openai_api_key:
        return OpenAICompatibleAdapter(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            provider_name="openai",
        )
    if provider == "gemini" and settings.gemini_api_key:
        return GeminiAdapter(api_key=settings.gemini_api_key, model=settings.gemini_model)
    if provider == "deepseek" and settings.deepseek_api_key:
        return OpenAICompatibleAdapter(
            api_key=settings.deepseek_api_key,
            model=settings.deepseek_model,
            provider_name="deepseek",
            base_url="https://api.deepseek.com/v1/chat/completions",
        )
    if provider == "qwen" and settings.dashscope_api_key:
        return OpenAICompatibleAdapter(
            api_key=settings.dashscope_api_key,
            model=settings.qwen_model,
            provider_name="qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        )
    return DemoSimulationAdapter()
