from __future__ import annotations

import json
import re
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
    thought_signature: str | None = None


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


def _safe_parse_json_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if not isinstance(raw_args, str) or not raw_args.strip():
        return {}
    try:
        parsed = json.loads(raw_args)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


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

        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": oai_messages,
            "tools": registry.openai_tools(),
            "tool_choice": "auto",
        }
        model_l = self.model_name.lower()
        if not any(model_l.startswith(pfx) for pfx in ("o1", "o3", "o4")):
            body["temperature"] = 0.2

        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()

        choice = data["choices"][0]["message"]
        calls = []
        for tc in choice.get("tool_calls") or []:
            parsed_args = _safe_parse_json_args(tc["function"].get("arguments"))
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
                tool_block = {
                    "type": "tool_result",
                    "tool_use_id": msg["tool_call_id"],
                    "content": json.dumps(msg["content"], ensure_ascii=False),
                }
                # Anthropic requires all tool_result blocks from a parallel turn inside ONE user message
                if (
                    anth_messages
                    and anth_messages[-1]["role"] == "user"
                    and isinstance(anth_messages[-1]["content"], list)
                    and anth_messages[-1]["content"]
                    and anth_messages[-1]["content"][0].get("type") == "tool_result"
                ):
                    anth_messages[-1]["content"].append(tool_block)
                else:
                    anth_messages.append({"role": "user", "content": [tool_block]})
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
                fn_resp_part = {
                    "functionResponse": {
                        "name": msg["tool_name"],
                        "response": {"result": msg["content"]},
                    }
                }
                # Gemini requires all functionResponse parts for a parallel turn in ONE user turn
                if (
                    contents
                    and contents[-1]["role"] == "user"
                    and contents[-1]["parts"]
                    and "functionResponse" in contents[-1]["parts"][0]
                ):
                    contents[-1]["parts"].append(fn_resp_part)
                else:
                    contents.append({"role": "user", "parts": [fn_resp_part]})
            elif msg["role"] == "assistant" and msg.get("tool_calls"):
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": msg["content"]})
                for tc in msg["tool_calls"]:
                    fc_part: dict[str, Any] = {
                        "functionCall": {"name": tc["name"], "args": tc["arguments"]}
                    }
                    if tc.get("thought_signature"):
                        fc_part["thoughtSignature"] = tc["thought_signature"]
                    parts.append(fc_part)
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
            if p.get("thought"):
                continue
            if "text" in p:
                text_parts.append(p["text"])
            elif "functionCall" in p:
                fc = p["functionCall"]
                calls.append(
                    ToolCallRequest(
                        id=f"gem_{uuid.uuid4().hex[:8]}",
                        name=fc["name"],
                        arguments=fc.get("args") or {},
                        thought_signature=p.get("thoughtSignature"),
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


_SHIFT_TIME_RANGE_RE = re.compile(
    r"(\d{1,2}:\d{2})\s*(?:-|–|—|~|至|到|to)\s*(\d{1,2}:\d{2})", re.IGNORECASE
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_MD_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:月|/)\s*(\d{1,2})(?:日|號|号)?(?!\d)")

_WEEKDAY_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("週一", ("週一", "周一", "星期一", "禮拜一", "礼拜一")),
    ("週二", ("週二", "周二", "星期二", "禮拜二", "礼拜二")),
    ("週三", ("週三", "周三", "星期三", "禮拜三", "礼拜三")),
    ("週四", ("週四", "周四", "星期四", "禮拜四", "礼拜四")),
    ("週五", ("週五", "周五", "星期五", "禮拜五", "礼拜五")),
    ("週六", ("週六", "周六", "星期六", "禮拜六", "礼拜六")),
    ("週日", ("週日", "周日", "週天", "周天", "星期日", "星期天", "禮拜日", "礼拜日", "禮拜天", "礼拜天")),
]
_EN_WEEKDAY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("週一", re.compile(r"\b(?:monday|mon)\b", re.IGNORECASE)),
    ("週二", re.compile(r"\b(?:tuesday|tue|tues)\b", re.IGNORECASE)),
    ("週三", re.compile(r"\b(?:wednesday|wed)\b", re.IGNORECASE)),
    ("週四", re.compile(r"\b(?:thursday|thu|thur|thurs)\b", re.IGNORECASE)),
    ("週五", re.compile(r"\b(?:friday|fri)\b", re.IGNORECASE)),
    ("週六", re.compile(r"\b(?:saturday|sat)\b", re.IGNORECASE)),
    ("週日", re.compile(r"\b(?:sunday|sun)\b", re.IGNORECASE)),
]


def _normalize_hhmm(raw: str) -> str:
    h_str, m_str = raw.split(":", 1)
    return f"{int(h_str):02d}:{m_str}"


def _parse_shift_date(prompt: str, week_days: list[dict[str, Any]]) -> tuple[str | None, bool]:
    """從廣東話／繁體／簡體／英文指令中解析目標排班日期。"""
    if not week_days:
        return None, False

    m_iso = _ISO_DATE_RE.search(prompt)
    if m_iso:
        return m_iso.group(1), True

    m_md = _MD_DATE_RE.search(prompt)
    if m_md:
        label = f"{int(m_md.group(1))}/{int(m_md.group(2))}"
        for d in week_days:
            if d.get("label") == label:
                return d["date"], True

    prompt_l = prompt.lower()
    relative_checks: list[tuple[int, tuple[str, ...]]] = [
        (3, ("大後日", "大後天", "大后日", "大后天")),
        (2, ("後日", "後天", "后日", "后天", "day after tomorrow")),
        (1, ("明日", "聽日", "明天", "聽晚", "聽朝", "明晚", "明早", "tomorrow")),
        (0, ("今日", "今天", "今晚", "今朝", "今晝", "today", "tonight")),
    ]
    for offset, keywords in relative_checks:
        if any(k in prompt_l for k in keywords):
            idx = min(offset, len(week_days) - 1)
            return week_days[idx]["date"], True

    for zh_wd, kws in _WEEKDAY_PATTERNS:
        if any(k in prompt for k in kws):
            for d in week_days:
                if d.get("weekday") == zh_wd:
                    return d["date"], True

    for zh_wd, pattern in _EN_WEEKDAY_PATTERNS:
        if pattern.search(prompt):
            for d in week_days:
                if d.get("weekday") == zh_wd:
                    return d["date"], True

    return None, False


def _parse_daypart_and_times(prompt: str) -> tuple[str, str | None, str, str, bool]:
    """解析時段（午市／晚市／全日）及起止時間。"""
    prompt_l = prompt.lower()
    explicit_daypart: str | None = None
    if any(k in prompt_l for k in ("午市", "午餐", "中午", "午更", "lunch", "midday")):
        explicit_daypart = "午市"
        start_t, end_t = "11:00", "15:00"
    elif any(k in prompt_l for k in ("全日", "全天", "full day", "full-day", "full")):
        explicit_daypart = "全日"
        start_t, end_t = "11:00", "22:00"
    elif any(k in prompt_l for k in ("晚市", "晚餐", "晚更", "今晚", "聽晚", "明晚", "夜晚", "dinner", "tonight", "evening")):
        explicit_daypart = "晚市"
        start_t, end_t = "16:30", "23:00"
    else:
        start_t, end_t = "16:30", "23:00"

    explicit_time = False
    m_time = _SHIFT_TIME_RANGE_RE.search(prompt)
    if m_time:
        start_t = _normalize_hhmm(m_time.group(1))
        end_t = _normalize_hhmm(m_time.group(2))
        explicit_time = True
        if explicit_daypart is None:
            sh = int(start_t.split(":")[0])
            eh = int(end_t.split(":")[0])
            if sh < 14 and eh <= 16:
                inferred_daypart = "午市"
            elif sh < 14 and eh >= 19:
                inferred_daypart = "全日"
            else:
                inferred_daypart = "晚市"
            return inferred_daypart, None, start_t, end_t, True

    return explicit_daypart or "晚市", explicit_daypart, start_t, end_t, explicit_time


def _parse_shift_role(prompt: str, known_roles: list[str] | None = None) -> str | None:
    """解析崗位名稱（優先匹配該餐廳自訂崗位，其次匹配香港餐飲常見崗位）。"""
    prompt_l = prompt.lower()
    if known_roles:
        # 優先匹配較長的餐廳真實崗位名稱（如「壽司師傅」「收銀員」「洗碗」「Barista」）
        for role in sorted({r.strip() for r in known_roles if r and r.strip()}, key=len, reverse=True):
            if role.lower() in prompt_l:
                return role
    if any(k in prompt_l for k in ("大廚", "總廚", "主廚", "大厨", "总厨", "主厨", "head chef", "sous chef", "chef")):
        return "大廚 / 總廚"
    if any(k in prompt_l for k in ("炒鍋", "師傅", "廚師", "炒锅", "师傅", "厨师", "廚房", "厨房", "line cook", "wok", "cook")):
        return "炒鍋師傅"
    if any(k in prompt_l for k in ("樓面", "侍應", "服務員", "楼面", "侍应", "服务员", "server", "waiter", "waitress", "floor")):
        return "樓面侍應"
    if any(k in prompt_l for k in ("水吧", "調酒", "调酒", "吧台", "吧檯", "bartender")) or re.search(
        r"\bbar\b", prompt_l
    ):
        return "水吧 / 調酒師"
    return None


def _match_staff_in_prompt(prompt: str, staff_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """依出現位置排序匹配提示詞中的真實餐廳員工（支援全名、英文名不分大小寫及部分姓名）。"""
    prompt_l = prompt.lower()
    found: list[tuple[int, dict[str, Any]]] = []
    matched_ids: set[str] = set()

    # 1) 完整姓名匹配（不分大小寫）
    for member in staff_list:
        name = str(member.get("name") or "").strip()
        if not name:
            continue
        idx = prompt_l.find(name.lower())
        if idx >= 0:
            found.append((idx, member))
            matched_ids.add(str(member.get("id") or name))

    # 2) 若尚未匹配，支援英文名 token（如 "Alex" 匹配 "Alex Wong"）或中文 2 字名字（如 "浩然" 匹配 "周浩然"）
    for member in staff_list:
        mid = str(member.get("id") or member.get("name") or "")
        if mid in matched_ids:
            continue
        name = str(member.get("name") or "").strip()
        if not name:
            continue
        tokens = [tok for tok in re.split(r"[\s·•/\-()（）]+", name) if len(tok) >= 2]
        if len(name) >= 3 and re.fullmatch(r"[\u4e00-\u9fff]+", name):
            tokens.append(name[-2:])
        for tok in tokens:
            tok_l = tok.lower()
            if re.fullmatch(r"[a-z0-9]+", tok_l):
                m = re.search(rf"\b{re.escape(tok_l)}\b", prompt_l)
                if m:
                    found.append((m.start(), member))
                    matched_ids.add(mid)
                    break
            else:
                idx = prompt_l.find(tok_l)
                if idx >= 0:
                    found.append((idx, member))
                    matched_ids.add(mid)
                    break

    found.sort(key=lambda item: item[0])
    return [m for _, m in found]


def _find_matching_shift(
    shifts: list[dict[str, Any]],
    target_date: str | None,
    explicit_daypart: str | None,
    explicit_role: str | None,
    staff_hint: dict[str, Any] | None = None,
    soft_role_hint: str | None = None,
    prefer_open: bool = False,
    avoid_staff_id: str | None = None,
) -> dict[str, Any] | None:
    """從 7 日更表中找出最吻合日期、時段、崗位及員工的現有班次。"""
    candidates = shifts
    if target_date:
        same_day = [s for s in candidates if s.get("shift_date") == target_date]
        if not same_day:
            return None
        candidates = same_day
    if explicit_role:
        same_role = [s for s in candidates if s.get("role") == explicit_role]
        if not same_role:
            return None
        candidates = same_role
    if target_date and explicit_daypart:
        same_dp = [s for s in candidates if s.get("daypart") == explicit_daypart]
        if not same_dp:
            return None
        candidates = same_dp

    best_shift: dict[str, Any] | None = None
    best_score = -1
    for sh in candidates:
        score = 0
        if target_date and sh.get("shift_date") == target_date:
            score += 8
        if explicit_daypart:
            if sh.get("daypart") == explicit_daypart:
                score += 10
            else:
                score -= 4
        if explicit_role:
            if sh.get("role") == explicit_role:
                score += 10
            else:
                score -= 4
        elif soft_role_hint and sh.get("role") == soft_role_hint:
            score += 5
        if staff_hint is not None:
            if sh.get("staff_member_id") == staff_hint.get("id"):
                score += 14
            else:
                score -= 6
        if prefer_open and sh.get("status") in ("open_gap", "callout"):
            score += 4
        if avoid_staff_id and sh.get("staff_member_id") != avoid_staff_id:
            score += 6

        if score > best_score:
            best_score = score
            best_shift = sh

    if best_shift is None or best_score <= 0:
        return None
    return best_shift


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
        has_time_range = bool(_SHIFT_TIME_RANGE_RE.search(user_prompt))
        has_role_word = _parse_shift_role(user_prompt) is not None
        has_daypart_or_shift_word = any(
            k in prompt_l
            for k in (
                "午市", "晚市", "全日", "午餐", "晚餐", "午更", "晚更", "更期", "班次", "一更",
                "聽日", "聽晚", "明日", "明天", "今日", "今天", "今晚", "後日", "後天",
                "週一", "週二", "週三", "週四", "週五", "週六", "週日", "星期", "禮拜",
                "lunch", "dinner", "shift", "today", "tomorrow",
            )
        )

        want_inventory = any(
            k in prompt_l
            for k in (
                "庫存", "備貨", "補貨", "叫貨", "採購", "臨期", "報損", "棄置", "食材", "供應商", "開市", "簡報", "盤點",
                "收市", "埋數", "核心成本",
                "库存", "采购", "盘点", "inventory", "par", "stock", "order", "po", "supplier", "waste",
                "morning", "prep", "brief", "closeout", "nightly", "pnl",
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
                "菜式", "餐牌", "菜單", "矩陣", "調價", "加價", "人氣", "明星菜", "滯銷", "定價", "售價",
                "菜品", "菜单", "调价", "menu", "reprice", "price", "plowhorse", "star", "engineering", "dish",
            )
        )
        want_shifts = (
            any(
                k in prompt_l
                for k in (
                    "更表", "排班", "編更", "编更", "補位", "補齊", "補滿", "補上", "補返", "填補", "補缺",
                    "頂班", "頂更", "代班", "請假", "欠人", "缺崗", "缺口", "空缺", "待補", "人工", "加班", "補鐘", "員工",
                    "開市", "簡報", "收市", "埋數", "核心成本",
                    "安排", "加一更", "加更", "新增班次", "加排", "排一更", "調更", "调更", "調班", "调班", "換人", "换人",
                    "改由", "頂上", "顶上", "頂替", "顶替", "轉俾", "轉畀", "當值", "当值", "返工", "返一更",
                    "取消班次", "取消更", "刪除班次", "刪除更", "删除班次", "刪走", "班次", "更期",
                    "顶班", "请假", "填补", "补齐", "shift", "schedule", "roster", "labor", "staff", "callout", "cover", "fill",
                    "overtime", "ot", "add shift", "new shift", "reassign", "swap", "cancel shift", "remove shift", "delete shift",
                    "morning", "prep", "brief", "closeout", "nightly", "pnl",
                )
            )
            or has_time_range
            or (has_role_word and has_daypart_or_shift_word)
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
        action_intent = (
            any(
                k in prompt_l
                for k in (
                    "採購", "叫貨", "補貨", "落單", "起草", "補位", "補齊", "補滿", "補上", "補返", "填補", "補缺",
                    "安排", "回覆", "調價", "加價", "微調", "售價", "whatsapp",
                    "推廣", "優惠", "回頭", "開市", "簡報", "巡檢", "優化", "處理", "建議",
                    "加一更", "加更", "新增", "加排", "排一更", "排班", "編更", "编更",
                    "調更", "调更", "調班", "调班", "換人", "换人", "換更", "换更", "換成", "换成",
                    "改由", "改為", "改为", "設為", "设为", "轉為", "转为",
                    "頂上", "顶上", "頂替", "顶替", "頂更", "代班", "轉俾", "轉畀", "當值", "当值", "返工", "返一更",
                    "取消", "刪除", "删除", "刪走", "删走", "俾", "畀",
                    "采购", "顶班", "填补", "补齐", "回复", "调价", "活动",
                    "order", "po", "restock", "draft", "create", "cover", "fill", "assign", "unassign", "reply",
                    "respond", "reprice", "price", "campaign", "outreach", "brief", "prep",
                    "sweep", "optimize", "reputation", "engineering", "win back",
                    "schedule", "add shift", "new shift", "reassign", "swap", "replace",
                    "cancel", "remove", "delete",
                )
            )
            or has_time_range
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

            # 2) 對話式智能排班（取消班次 / 調更換人 / 新增班次）及多缺口智能補位邏輯
            scheduling_write_tools = {
                "assign_shift_coverage",
                "schedule_staff_shift",
                "reassign_staff_shift",
                "remove_staff_shift",
            }
            if "get_shift_schedule" in tool_results and not (called_names & scheduling_write_tools):
                sched_data = tool_results["get_shift_schedule"][-1]
                week_days = sched_data.get("week_days") or []
                staff_list = sched_data.get("staff") or []
                shifts_list = sched_data.get("shifts") or []

                known_roles = [
                    str(m.get("role") or "") for m in staff_list if m.get("role")
                ] + [
                    str(sh.get("role") or "") for sh in shifts_list if sh.get("role")
                ]
                target_date, explicit_date = _parse_shift_date(user_prompt, week_days)
                daypart, explicit_daypart, start_t, end_t, explicit_time = _parse_daypart_and_times(user_prompt)
                explicit_role = _parse_shift_role(user_prompt, known_roles=known_roles)
                matched_staff = _match_staff_in_prompt(user_prompt, staff_list)

                source_staff: dict[str, Any] | None = None
                target_staff: dict[str, Any] | None = None
                if len(matched_staff) >= 2:
                    source_staff = matched_staff[0]
                    target_staff = matched_staff[-1]
                elif len(matched_staff) == 1:
                    target_staff = matched_staff[0]

                is_generic_playbook = any(
                    k in prompt_l for k in ("開市備貨", "開市簡報", "開市", "簡報", "morning", "prep", "brief")
                )
                is_unassign_cue = (
                    any(
                        k in prompt_l
                        for k in (
                            "設為空缺", "設為待補", "改為空缺", "改為待補", "轉為空缺", "轉為待補",
                            "设为空缺", "改为空缺", "转为空缺", "取消指派", "不指派", "無人當值", "無人", "留空",
                            "unassign", "leave open",
                        )
                    )
                    and not any(k in prompt_l for k in ("改由", "補位", "補上", "補返", "填補", "頂上", "頂替", "頂班"))
                )
                is_cancel_intent = (
                    any(k in prompt_l for k in ("取消", "刪除", "删除", "刪走", "删走", "cancel", "remove", "delete"))
                    and not is_unassign_cue
                    and (has_daypart_or_shift_word or has_role_word or bool(matched_staff))
                )
                is_reassign_kw = any(
                    k in prompt_l
                    for k in (
                        "改由", "換人", "换人", "換更", "换更", "換成", "换成", "換俾", "轉俾", "轉畀",
                        "調更", "调更", "調班", "调班", "頂上", "顶上", "頂替", "顶替", "頂更", "代班",
                        "改為", "改为", "設為", "设为", "轉為", "转为",
                        "swap", "reassign", "replace",
                    )
                )
                is_named_gap_fill = (
                    target_staff is not None
                    and not is_generic_playbook
                    and not is_unassign_cue
                    and any(
                        k in prompt_l
                        for k in (
                            "補位", "補上", "補返", "填補", "補缺", "頂班", "顶班", "頂更", "代班",
                            "缺口", "空缺", "請假", "请假", "cover", "callout", "fill",
                        )
                    )
                )
                is_explicit_add_kw = any(
                    k in prompt_l for k in ("加一更", "加更", "新增", "加排", "排一更", "add shift", "new shift")
                )
                is_add_kw = (
                    is_explicit_add_kw
                    or any(
                        k in prompt_l
                        for k in ("安排", "排班", "編更", "编更", "俾", "畀", "叫", "返工", "返一更", "schedule", "add a")
                    )
                    or explicit_time
                )
                is_gap_only_prompt = (
                    any(
                        k in prompt_l
                        for k in (
                            "補位", "補齊", "補滿", "填補", "補缺", "請假", "请假", "欠人", "缺崗",
                            "缺口", "空缺", "待補", "callout", "fill",
                        )
                    )
                    and not is_explicit_add_kw
                    and not is_unassign_cue
                    and target_staff is None
                )

                handled_conversational_shift = False

                # (a) 取消／刪除班次
                if is_cancel_intent and not is_generic_playbook:
                    handled_conversational_shift = True
                    match_sh = _find_matching_shift(
                        shifts=shifts_list,
                        target_date=target_date if explicit_date else None,
                        explicit_daypart=explicit_daypart,
                        explicit_role=explicit_role,
                        staff_hint=matched_staff[0] if matched_staff else None,
                    )
                    if match_sh is not None:
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="remove_staff_shift",
                                arguments={"shift_id": match_sh["shift_id"]},
                            )
                        )

                # (b) 調更／換人／設為空缺／指定員工頂替現有班次或空缺
                elif (is_reassign_kw or is_named_gap_fill or is_unassign_cue) and not is_generic_playbook:
                    handled_conversational_shift = True
                    new_staff = None if is_unassign_cue else target_staff
                    staff_hint = source_staff if source_staff is not None else (target_staff if is_unassign_cue else None)
                    soft_role = (
                        new_staff["role"]
                        if (explicit_role is None and new_staff is not None and source_staff is None)
                        else None
                    )
                    match_sh = _find_matching_shift(
                        shifts=shifts_list,
                        target_date=target_date if explicit_date else None,
                        explicit_daypart=explicit_daypart,
                        explicit_role=explicit_role,
                        staff_hint=staff_hint,
                        soft_role_hint=soft_role,
                        prefer_open=(source_staff is None and not is_unassign_cue),
                        avoid_staff_id=new_staff["id"] if (new_staff is not None and not is_unassign_cue) else None,
                    )
                    if match_sh is not None:
                        reassign_args: dict[str, Any] = {
                            "shift_id": match_sh["shift_id"],
                            "notes": "老闆透過 AI 對話調更安排",
                        }
                        if new_staff is not None:
                            reassign_args["staff_member_id"] = new_staff["id"]
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="reassign_staff_shift",
                                arguments=reassign_args,
                            )
                        )
                    elif new_staff is not None and not is_unassign_cue:
                        # 該日期／時段／崗位尚未建立班次時，自動新增並指派予指定員工
                        chosen_date = target_date or (
                            week_days[1]["date"] if len(week_days) > 1 else (week_days[0]["date"] if week_days else "")
                        )
                        chosen_role = explicit_role or new_staff["role"]
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="schedule_staff_shift",
                                arguments={
                                    "shift_date": chosen_date,
                                    "daypart": daypart,
                                    "role": chosen_role,
                                    "start_time": start_t,
                                    "end_time": end_t,
                                    "staff_member_id": new_staff["id"],
                                    "notes": "老闆透過 AI 對話調更自動新增班次",
                                },
                            )
                        )

                # (c) 新增班次（指定員工或建立待補空缺）
                elif (
                    is_add_kw
                    and not is_generic_playbook
                    and not is_gap_only_prompt
                    and (
                        target_staff is not None
                        or explicit_date
                        or explicit_time
                        or (explicit_role is not None and explicit_daypart is not None)
                    )
                ):
                    handled_conversational_shift = True
                    chosen_date = target_date or (
                        week_days[1]["date"] if len(week_days) > 1 else (week_days[0]["date"] if week_days else "")
                    )
                    chosen_role = explicit_role or (target_staff["role"] if target_staff else "樓面侍應")
                    sched_args: dict[str, Any] = {
                        "shift_date": chosen_date,
                        "daypart": daypart,
                        "role": chosen_role,
                        "start_time": start_t,
                        "end_time": end_t,
                        "notes": "老闆透過 AI 對話排班新增",
                    }
                    if target_staff is not None and not is_unassign_cue:
                        sched_args["staff_member_id"] = target_staff["id"]
                    phase2_calls.append(
                        ToolCallRequest(
                            id=f"tc_{uuid.uuid4().hex[:8]}",
                            name="schedule_staff_shift",
                            arguments=sched_args,
                        )
                    )

                # (d) 智能補位：按最低加班成本及避免同時段重疊原則，自動為所有符合條件的請假／缺人更期安排補位
                if not handled_conversational_shift and any(
                    k in prompt_l
                    for k in (
                        "更表", "排班", "編更", "補位", "補齊", "補滿", "填補", "補缺", "頂班", "請假", "欠人",
                        "缺口", "空缺", "待補", "開市", "備貨", "簡報",
                        "顶班", "填补", "补齐", "shift", "schedule", "cover", "fill", "callout", "morning", "prep", "brief",
                    )
                ):
                    gaps = sched_data.get("open_gaps") or []
                    target_gaps = gaps
                    if not is_generic_playbook and (explicit_date or explicit_daypart or explicit_role):
                        filtered = [
                            g
                            for g in gaps
                            if (not explicit_date or g.get("shift_date") == target_date)
                            and (not explicit_daypart or g.get("daypart") == explicit_daypart)
                            and (not explicit_role or g.get("role") == explicit_role)
                        ]
                        if filtered:
                            target_gaps = filtered

                    staff_by_id = {m["id"]: m for m in staff_list if m.get("id")}
                    projected_hours = {
                        m["id"]: float(m.get("hours_scheduled_this_week", 0.0))
                        for m in staff_list
                        if m.get("id")
                    }
                    booked_slots: set[tuple[str, str, str]] = {
                        (str(sh["staff_member_id"]), str(sh.get("shift_date") or ""), str(sh.get("daypart") or ""))
                        for sh in shifts_list
                        if sh.get("staff_member_id") and sh.get("status") in ("scheduled", "covered")
                    }

                    for gap in target_gaps[:5]:
                        cands = gap.get("eligible_candidates") or []
                        if not cands:
                            continue
                        shift_hours = float(gap.get("hours", 0.0))
                        g_date = str(gap.get("shift_date") or "")
                        g_daypart = str(gap.get("daypart") or "")
                        scored: list[tuple[float, int, float, float, dict[str, Any]]] = []
                        for c in cands:
                            sid = str(c["staff_member_id"])
                            cur_h = projected_hours.get(sid, float(c.get("current_weekly_hours", 0.0)))
                            new_h = round(cur_h + shift_hours, 1)
                            ot_h = round(min(shift_hours, max(0.0, new_h - 40.0)), 1)
                            rate = float(staff_by_id.get(sid, {}).get("hourly_rate", 82.0))
                            reg_h = max(0.0, shift_hours - ot_h)
                            cost = round(reg_h * rate + ot_h * rate * 1.5, 2)
                            conflict = 1 if (sid, g_date, g_daypart) in booked_slots else 0
                            scored.append((ot_h, conflict, cost, cur_h, c))
                        scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
                        ot_h, _, _, _, best = scored[0]
                        best_sid = str(best["staff_member_id"])
                        projected_hours[best_sid] = round(
                            projected_hours.get(best_sid, float(best.get("current_weekly_hours", 0.0))) + shift_hours, 1
                        )
                        booked_slots.add((best_sid, g_date, g_daypart))
                        phase2_calls.append(
                            ToolCallRequest(
                                id=f"tc_{uuid.uuid4().hex[:8]}",
                                name="assign_shift_coverage",
                                arguments={
                                    "shift_id": gap["shift_id"],
                                    "staff_member_id": best_sid,
                                    "notes": f"備膳智腦按最低 OT 加班成本推薦（預計加班 {ot_h}h）。",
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
                and any(k in prompt_l for k in ("菜式", "餐牌", "菜單", "矩陣", "調價", "加價", "微調", "售價", "人氣", "優化", "菜品", "调价", "menu", "reprice", "price", "engineering", "plowhorse", "optimize"))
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
            auto_covered = sum(
                1
                for r in tool_results.get("assign_shift_coverage", [])
                if r.get("status") != "pending_approval" and "error" not in r
            )
            auto_reassign_covered = sum(
                1
                for r in tool_results.get("reassign_staff_shift", [])
                if r.get("status") == "covered" and "error" not in r
            )
            auto_unassigned = sum(
                1
                for r in tool_results.get("reassign_staff_shift", [])
                if r.get("status") == "open_gap" and "error" not in r
            )
            auto_added = sum(
                1
                for r in tool_results.get("schedule_staff_shift", [])
                if r.get("status") != "pending_approval" and "error" not in r
            )
            auto_added_open = sum(
                1
                for r in tool_results.get("schedule_staff_shift", [])
                if r.get("status") == "open_gap" and "error" not in r
            )
            auto_removed = sum(
                1
                for r in tool_results.get("remove_staff_shift", [])
                if r.get("deleted") is True and "error" not in r
            )
            added_labor_cost = sum(
                float(r.get("estimated_cost", 0.0))
                for r in (
                    tool_results.get("assign_shift_coverage", []) + tool_results.get("schedule_staff_shift", [])
                )
                if r.get("status") not in ("pending_approval", "open_gap") and "error" not in r
            )
            orig_gaps = int(sc.get("open_gaps_count", 0))
            filled_now = auto_covered + auto_reassign_covered
            rem_gaps = max(0, orig_gaps - filled_now + auto_unassigned + auto_added_open)
            total_shifts_now = max(0, int(sc.get("total_shifts", 0)) + auto_added - auto_removed)
            labor_now = float(sc.get("projected_labor_cost_usd", 0.0)) + added_labor_cost
            if filled_now > 0:
                gap_line = (
                    f"- **待補缺人 / 請假更期**：未來 {total_shifts_now} 更原有 {orig_gaps} 個缺口，"
                    f"本次已自動補位 **{filled_now}** 更，尚餘 **{rem_gaps}** 個待補缺口"
                )
            else:
                gap_line = f"- **待補缺人 / 請假更期**：未來 {total_shifts_now} 更中存在 **{rem_gaps}** 個缺口"
            sections.append(
                f"### 更表編排與人工預警\n"
                f"{gap_line}\n"
                f"- **已編更預計人工**：HK${labor_now:,.2f}\n"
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
            "add_staff_member",
            "assign_shift_coverage",
            "schedule_staff_shift",
            "reassign_staff_shift",
            "remove_staff_shift",
            "publish_review_reply",
            "update_menu_item_price",
            "launch_guest_outreach_campaign",
            "log_inventory_waste",
        ):
            for res in tool_results.get(write_tool, []):
                if res.get("status") == "pending_approval":
                    action_lines.append(
                        f"- **【已送入待批核 · 等待老闆授權覆寫】** {res.get('title')} —— _{res.get('policy_reason')}_（編號：`{res.get('approval_id')}`；請於下方直接點擊「授權覆寫並立即執行」或於「待老闆批核」確認）"
                    )
                elif "error" in res:
                    action_lines.append(f"- **【攔截／異常】** `{write_tool}`：{res['error']}")
                elif write_tool == "add_staff_member":
                    action_lines.append(
                        f"- **【已新增員工】** **{res.get('name')}**（{res.get('role')}，時薪 HK${float(res.get('hourly_rate', 0)):.0f}/h，每週上限 {res.get('max_weekly_hours', 40)}h）已寫入員工名單，可即時於更表指派。"
                    )
                elif write_tool == "assign_shift_coverage":
                    daypart_lbl = f" {res.get('daypart')}" if res.get("daypart") else ""
                    time_span = (
                        f"（{res.get('start_time')}-{res.get('end_time')}）"
                        if res.get("start_time") and res.get("end_time")
                        else ""
                    )
                    proj_h = res.get("projected_weekly_hours")
                    ot_h = res.get("overtime_hours", 0.0)
                    cost_val = res.get("estimated_cost", 0.0)
                    hrs_note = f"，本週累計 {proj_h}h" if proj_h is not None else ""
                    ot_note = f"／OT {ot_h}h" if ot_h and ot_h > 0 else "／零加班"
                    notif = res.get("notification") or ""
                    action_lines.append(
                        f"- **【已自動執行 · 更表補位】** {res.get('shift_date')}{daypart_lbl} {res.get('role')}{time_span}"
                        f" → **{res.get('assigned_to')}**（預估人工 HK${cost_val:,.2f}{hrs_note}{ot_note}，已同步更新更表）。{notif}"
                    )
                elif write_tool == "schedule_staff_shift":
                    staff_lbl = res.get("staff_name") or "待補空缺"
                    hrs_val = res.get("hours", 0.0)
                    cost_val = res.get("estimated_cost", 0.0)
                    proj_h = res.get("projected_weekly_hours", 0.0)
                    ot_h = res.get("overtime_hours", 0.0)
                    extra = f"，本週累計 {proj_h}h" + (f"／OT {ot_h}h" if ot_h > 0 else "") if res.get("staff_name") else ""
                    notif = res.get("notification") or ""
                    action_lines.append(
                        f"- **【已新增班次】** {res.get('shift_date')} {res.get('daypart')} {res.get('role')}"
                        f"（{res.get('start_time')}-{res.get('end_time')}，{hrs_val}h）→ **{staff_lbl}**"
                        f"（預估人工 HK${cost_val:,.2f}{extra}）。{notif}"
                    )
                elif write_tool == "reassign_staff_shift":
                    prev_lbl = res.get("previous_staff_name") or "待補缺口"
                    new_lbl = res.get("staff_name") or "待補空缺"
                    cost_val = res.get("estimated_cost", 0.0)
                    proj_h = res.get("projected_weekly_hours", 0.0)
                    ot_h = res.get("overtime_hours", 0.0)
                    time_span = (
                        f"（{res.get('start_time')}-{res.get('end_time')}）"
                        if res.get("start_time") and res.get("end_time")
                        else ""
                    )
                    extra = (
                        f"（本週累計 {proj_h}h" + (f"／OT {ot_h}h" if ot_h > 0 else "") + f"，預估人工 HK${cost_val:,.2f}）"
                        if res.get("staff_name")
                        else ""
                    )
                    notif = res.get("notification") or ""
                    action_lines.append(
                        f"- **【已更新調更】** {res.get('shift_date')} {res.get('daypart')} {res.get('role')}{time_span}："
                        f"{prev_lbl} → **{new_lbl}**{extra}。{notif}"
                    )
                elif write_tool == "remove_staff_shift":
                    notif = res.get("notification") or (
                        f"已取消並刪除班次：{res.get('shift_date')} {res.get('daypart', '')} {res.get('role')}。"
                    )
                    action_lines.append(f"- **【已取消班次】** {notif}")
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
            base_url=settings.openai_base_url,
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
