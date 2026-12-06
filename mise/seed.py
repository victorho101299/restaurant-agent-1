from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mise.auth import hash_password
from mise.config import Settings, get_settings
from mise.harness.policy import compute_idempotency_key
from mise.models import (
    ApprovalRequest,
    AuditLog,
    DailySalesMetric,
    GuestReview,
    InventoryItem,
    MenuItem,
    PurchaseOrder,
    Reservation,
    RestaurantTenant,
    ShiftAssignment,
    StaffMember,
    UserAccount,
    WasteLog,
)

# 12 間香港獨立餐飲種子餐廳（涵蓋港島、九龍及新界核心商圈，貼合一人公司 10–25 間客戶規模）
COHORT_RESTAURANTS = [
    {
        "slug": "wan-chai-bistro",
        "name": "灣仔小館 · 現代粵菜",
        "owner_name": "林婉清",
        "owner_email": "lin@wanchaibistro.hk",
        "concept": "現代粵菜小館",
        "city": "香港·灣仔星街",
        "seats": 58,
        "pos_provider": "eats365_mock",
        "target_food_cost_pct": 30.0,
        "target_labor_cost_pct": 28.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 2000.0,
        "monthly_plan_mrr_usd": 2280.0,
        "monthly_llm_spend_usd": 62.40,
        "stress": 1.07,
    },
    {
        "slug": "tst-hotpot",
        "name": "尖沙咀老火湯鍋",
        "owner_name": "陳志遠",
        "owner_email": "chan@tsthotpot.hk",
        "concept": "港式養生湯底火鍋",
        "city": "九龍·尖沙咀厚福街",
        "seats": 84,
        "pos_provider": "ichef_mock",
        "target_food_cost_pct": 33.0,
        "target_labor_cost_pct": 25.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 2500.0,
        "monthly_plan_mrr_usd": 2480.0,
        "monthly_llm_spend_usd": 71.80,
        "stress": 0.99,
    },
    {
        "slug": "central-izakaya",
        "name": "中環炭火居酒屋",
        "owner_name": "鄭浩宇",
        "owner_email": "cheng@centralizakaya.hk",
        "concept": "日式串燒清酒居酒",
        "city": "香港·中環蘇豪",
        "seats": 46,
        "pos_provider": "eats365_mock",
        "target_food_cost_pct": 31.0,
        "target_labor_cost_pct": 29.0,
        "target_prime_cost_pct": 60.0,
        "autonomy_mode": "advisory",
        "auto_approve_po_limit": 0.0,
        "monthly_plan_mrr_usd": 2680.0,
        "monthly_llm_spend_usd": 54.20,
        "stress": 1.08,
    },
    {
        "slug": "cwb-dimsum",
        "name": "銅鑼灣手作點心茶樓",
        "owner_name": "梁嘉欣",
        "owner_email": "leung@cwbdimsum.hk",
        "concept": "港式手工點心",
        "city": "香港·銅鑼灣利園",
        "seats": 92,
        "pos_provider": "gpos_mock",
        "target_food_cost_pct": 29.0,
        "target_labor_cost_pct": 29.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 2200.0,
        "monthly_plan_mrr_usd": 2480.0,
        "monthly_llm_spend_usd": 78.60,
        "stress": 1.01,
    },
    {
        "slug": "mk-cha-chaan-teng",
        "name": "旺角冰室 · 懷舊茶餐廳",
        "owner_name": "周明軒",
        "owner_email": "chow@mkbingsutt.hk",
        "concept": "港式懷舊茶餐廳",
        "city": "九龍·旺角亞皆老街",
        "seats": 54,
        "pos_provider": "ichef_mock",
        "target_food_cost_pct": 28.0,
        "target_labor_cost_pct": 28.0,
        "target_prime_cost_pct": 56.0,
        "autonomy_mode": "autopilot_bounded",
        "auto_approve_po_limit": 1800.0,
        "monthly_plan_mrr_usd": 1680.0,
        "monthly_llm_spend_usd": 38.50,
        "stress": 0.96,
    },
    {
        "slug": "sheung-wan-cafe",
        "name": "上環精品咖啡烘焙室",
        "owner_name": "沈佳寧",
        "owner_email": "shum@swroastery.hk",
        "concept": "手沖咖啡與酸種烘焙",
        "city": "香港·上環太平山街",
        "seats": 36,
        "pos_provider": "eats365_mock",
        "target_food_cost_pct": 26.0,
        "target_labor_cost_pct": 30.0,
        "target_prime_cost_pct": 56.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 1500.0,
        "monthly_plan_mrr_usd": 1880.0,
        "monthly_llm_spend_usd": 45.10,
        "stress": 1.03,
    },
    {
        "slug": "kln-city-thai",
        "name": "九龍城正宗泰菜館",
        "owner_name": "劉強",
        "owner_email": "lau@klncitythai.hk",
        "concept": "九龍城泰式小館",
        "city": "九龍·九龍城衙前圍道",
        "seats": 72,
        "pos_provider": "gpos_mock",
        "target_food_cost_pct": 31.0,
        "target_labor_cost_pct": 27.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 2000.0,
        "monthly_plan_mrr_usd": 1980.0,
        "monthly_llm_spend_usd": 53.90,
        "stress": 1.05,
    },
    {
        "slug": "ssp-noodle",
        "name": "深水埗竹昇雲吞麵家",
        "owner_name": "馬俊傑",
        "owner_email": "ma@sspnoodle.hk",
        "concept": "傳統竹昇麵與牛腩",
        "city": "九龍·深水埗福榮街",
        "seats": 42,
        "pos_provider": "dimpos_mock",
        "target_food_cost_pct": 27.0,
        "target_labor_cost_pct": 28.0,
        "target_prime_cost_pct": 55.0,
        "autonomy_mode": "autopilot_bounded",
        "auto_approve_po_limit": 1600.0,
        "monthly_plan_mrr_usd": 1680.0,
        "monthly_llm_spend_usd": 34.20,
        "stress": 0.97,
    },
    {
        "slug": "tai-hang-ramen",
        "name": "大坑濃湯拉麵屋",
        "owner_name": "李婷",
        "owner_email": "lee@taihangramen.hk",
        "concept": "職人濃湯拉麵",
        "city": "香港·大坑浣紗街",
        "seats": 34,
        "pos_provider": "eats365_mock",
        "target_food_cost_pct": 29.0,
        "target_labor_cost_pct": 29.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 1800.0,
        "monthly_plan_mrr_usd": 1980.0,
        "monthly_llm_spend_usd": 48.70,
        "stress": 1.04,
    },
    {
        "slug": "sai-ying-pun-wine",
        "name": "西營盤自然酒小酒館",
        "owner_name": "顧思琪",
        "owner_email": "koo@sypwinebar.hk",
        "concept": "歐陸小碟與自然酒",
        "city": "香港·西營盤高街",
        "seats": 48,
        "pos_provider": "eats365_mock",
        "target_food_cost_pct": 28.0,
        "target_labor_cost_pct": 29.0,
        "target_prime_cost_pct": 57.0,
        "autonomy_mode": "advisory",
        "auto_approve_po_limit": 1000.0,
        "monthly_plan_mrr_usd": 2280.0,
        "monthly_llm_spend_usd": 42.30,
        "stress": 0.98,
    },
    {
        "slug": "sha-tin-roast",
        "name": "沙田明爐燒味茶居",
        "owner_name": "趙磊",
        "owner_email": "chiu@shatinroast.hk",
        "concept": "明爐燒鵝與粵式燒味",
        "city": "新界·沙田市中心",
        "seats": 68,
        "pos_provider": "gpos_mock",
        "target_food_cost_pct": 32.0,
        "target_labor_cost_pct": 26.0,
        "target_prime_cost_pct": 58.0,
        "autonomy_mode": "copilot",
        "auto_approve_po_limit": 2400.0,
        "monthly_plan_mrr_usd": 2280.0,
        "monthly_llm_spend_usd": 66.10,
        "stress": 1.06,
    },
    {
        "slug": "kwun-tong-fusion",
        "name": "觀塘工廈西日小館",
        "owner_name": "王靜",
        "owner_email": "wong@ktfusion.hk",
        "concept": "工廈西日創意料理",
        "city": "九龍·觀塘巧明街",
        "seats": 64,
        "pos_provider": "ichef_mock",
        "target_food_cost_pct": 30.0,
        "target_labor_cost_pct": 27.0,
        "target_prime_cost_pct": 57.0,
        "autonomy_mode": "advisory",
        "auto_approve_po_limit": 0.0,
        "monthly_plan_mrr_usd": 1980.0,
        "monthly_llm_spend_usd": 49.40,
        "stress": 1.02,
    },
]


def _menu_templates_for_concept(concept: str) -> list[tuple[str, str, float, float, int]]:
    if "火鍋" in concept:
        return [
            ("手切本地騸牯牛頸脊", "招牌肉類", 298.0, 118.0, 165),  # Plowhorse
            ("花膠濃雞湯老火鍋底", "招牌湯底", 248.0, 62.0, 180),  # Star
            ("手打鮮蝦滑拼墨魚滑", "手工丸滑", 128.0, 32.0, 155),  # Star
            ("日本廣島生蠔（半打）", "生猛海鮮", 168.0, 42.0, 52),  # Puzzle
            ("即炸黃金響鈴", "人氣配料", 68.0, 14.0, 210),
            ("自家製竹蔗茅根（渣）", "解膩飲品", 58.0, 11.0, 190),
            ("黑芝麻奶凍", "甜品", 48.0, 21.0, 28),  # Dog
        ]
    if "茶餐廳" in concept or "麵" in concept:
        return [
            ("招牌黯然銷魂叉燒滑蛋飯", "招牌主食", 78.0, 29.5, 290),  # Plowhorse
            ("沙嗲牛肉公仔麵", "人氣常餐", 64.0, 17.0, 260),  # Star
            ("鮮蝦雲吞竹昇幼麵", "招牌麵食", 62.0, 15.5, 240),  # Star
            ("厚切鮮油菠蘿包配絲襪奶茶", "下午茶", 52.0, 11.5, 95),  # Puzzle
            ("脆皮西多士", "小食", 44.0, 10.0, 175),
            ("香滑凍絲襪奶茶", "水吧飲品", 26.0, 4.8, 340),
            ("紅豆冰沙", "水吧飲品", 34.0, 14.5, 36),  # Dog
        ]
    if "點心" in concept or "燒味" in concept:
        return [
            ("古法筍尖鮮蝦餃", "經典點心", 52.0, 19.5, 255),  # Plowhorse
            ("黑松露脆皮燒鵝（例牌）", "明爐燒味", 198.0, 54.0, 155),  # Star
            ("金網鮮蝦紅米腸", "人氣點心", 58.0, 15.0, 210),  # Star
            ("鮑魚雞粒酥", "臻選點心", 68.0, 16.5, 62),  # Puzzle
            ("流沙奶黃包", "經典點心", 44.0, 10.5, 190),
            ("楊枝甘露", "甜品", 46.0, 11.2, 165),
            ("杏汁燉蛋白", "甜品", 48.0, 21.5, 29),  # Dog
        ]
    return [
        ("脆皮黑毛豬叉燒", "招牌主菜", 188.0, 74.0, 195),  # Plowhorse
        ("花雕蛋白蒸藍花蟹", "招牌海鮮", 368.0, 102.0, 132),  # Star
        ("秘製欖菜四季豆炒和牛粒", "招牌小炒", 228.0, 62.0, 154),  # Star
        ("二十年陳皮蒸東星斑", "時令海鮮", 428.0, 118.0, 46),  # Puzzle
        ("冰鎮話梅車厘茄", "前菜冷盤", 68.0, 15.0, 182),
        ("生磨蛋白杏仁茶", "甜品", 56.0, 12.5, 148),
        ("煙燻溏心蛋拼海蜇", "前菜冷盤", 78.0, 34.0, 32),  # Dog
        ("冷泡武夷大紅袍／精釀生啤", "酒水茶飲", 68.0, 13.5, 205),
    ]


def provision_tenant_sample_data(
    db: Session,
    tenant: RestaurantTenant,
    seed_index: int = 0,
    stress: float = 1.02,
    include_pending_approvals: bool = False,
) -> None:
    """為單間香港獨立餐廳生成貼近實戰的庫存、POS、更表、OpenRice 食評及訂座資料。"""
    rng = random.Random(3000 + seed_index * 83)
    today = date.today()

    # 1. 香港供應鏈庫存（大昌行、油麻地果欄、香港仔活海鮮、本地糧油行、屈臣氏酒窖）
    inv_specs = [
        ("PRO-101", "西班牙黑毛豬梅頭 / 本地騸牯牛", "肉類海鮮", "斤", 10.0, 32.0, 16.0, 96.0, "大昌行食品批發", 1, today + timedelta(days=2)),
        ("PRO-102", "香港仔活藍花蟹 / 海中蝦", "肉類海鮮", "斤", 8.0, 24.0, 12.0, 128.0, "香港仔活海鮮批發", 1, today + timedelta(days=2)),
        ("PRD-201", "本地有機菜心 / 鮮竹筍", "果欄鮮蔬", "箱", 2.0, 6.0, 3.0, 145.0, "油麻地果欄鮮蔬直供", 1, today + timedelta(days=3)),
        ("PRD-202", "薑蔥蒜及香草配料箱", "果欄鮮蔬", "箱", 4.5, 6.0, 2.5, 118.0, "油麻地果欄鮮蔬直供", 1, today + timedelta(days=5)),
        ("DRY-301", "頭抽生抽及十年花雕組", "糧油乾貨", "箱", 2.0, 6.0, 3.0, 248.0, "太古／本地糧油行", 2, today + timedelta(days=120)),
        ("DRY-302", "非基因改造純正花生油", "糧油乾貨", "罐", 3.5, 10.0, 5.0, 215.0, "太古／本地糧油行", 2, today + timedelta(days=90)),
        ("DAI-401", "黑白淡奶 / 北海道3.6鮮奶", "奶類水吧", "箱", 2.0, 7.0, 3.5, 168.0, "大昌行食品批發", 2, today + timedelta(days=3)),
        ("BEV-501", "精選清酒 / 手工精釀啤酒整箱", "酒水飲品", "箱", 1.5, 5.0, 2.5, 560.0, "屈臣氏酒窖批發", 3, None),
    ]
    created_inv: list[InventoryItem] = []
    for sku, name, cat, unit, on_hand, par, rop, cost, supplier, lead, exp in inv_specs:
        jitter = round(rng.uniform(0.93, 1.07), 2)
        item = InventoryItem(
            tenant_id=tenant.id,
            sku=sku,
            name=name,
            category=cat,
            unit=unit,
            on_hand=round(on_hand * (0.9 if seed_index % 2 == 0 else 1.0), 1),
            par_level=par,
            reorder_point=rop,
            unit_cost=round(cost * jitter, 2),
            supplier_name=supplier,
            lead_time_days=lead,
            expires_on=exp,
        )
        db.add(item)
        created_inv.append(item)
    db.flush()

    db.add(
        WasteLog(
            tenant_id=tenant.id,
            inventory_item_id=created_inv[2].id,
            item_name=created_inv[2].name,
            quantity=1.5,
            unit=created_inv[2].unit,
            cost_impact=round(1.5 * created_inv[2].unit_cost, 2),
            reason="葉菜隔夜耗損",
        )
    )
    db.add(
        PurchaseOrder(
            tenant_id=tenant.id,
            supplier_name="油麻地果欄鮮蔬直供",
            status="delivered",
            items_json=[{"sku": "PRD-202", "name": "薑蔥蒜及香草配料箱", "quantity": 4, "unit": "箱", "line_total": 472.0}],
            total_cost=472.0,
            expected_delivery_date=today - timedelta(days=1),
            external_reference=f"PO-HK-{tenant.slug[:5].upper()}-9012",
            created_by="agent",
        )
    )

    # 2. 近14日 POS 營業額與核心成本數據（港幣 HK$）
    base_sales = tenant.seats * rng.uniform(340.0, 490.0)
    weather_notes = ["晴朗", "多雲", "黃雨午市略靜", "晴朗", "週五晚市爆場", "週末兩輪翻檯", "平日熟客回流"]
    for offset in range(14, 0, -1):
        bdate = today - timedelta(days=offset)
        dow = bdate.weekday()
        weekend_mult = 1.42 if dow in (4, 5) else (1.16 if dow == 6 else 0.86)
        gross = round(base_sales * weekend_mult * rng.uniform(0.92, 1.09), 2)
        bev_share = rng.uniform(0.16, 0.28)
        bev_sales = round(gross * bev_share, 2)
        food_sales = round(gross - bev_sales, 2)
        avg_chk = rng.uniform(115.0, 285.0)
        covers = max(32, int(gross / avg_chk))

        fc_pct = (tenant.target_food_cost_pct / 100.0) * stress * rng.uniform(0.95, 1.07)
        lc_pct = (tenant.target_labor_cost_pct / 100.0) * (1.04 if dow in (0, 1) else 0.96) * rng.uniform(0.96, 1.05)
        comps = round(gross * rng.uniform(0.011, 0.029), 2)

        db.add(
            DailySalesMetric(
                tenant_id=tenant.id,
                business_date=bdate,
                gross_sales=gross,
                food_sales=food_sales,
                beverage_sales=bev_sales,
                covers=covers,
                food_cost=round(food_sales * fc_pct, 2),
                labor_cost=round(gross * lc_pct, 2),
                comps_and_voids=comps,
                weather_note=weather_notes[(offset + seed_index) % len(weather_notes)],
            )
        )

    # 3. 餐牌毛利工程菜式
    for m_name, m_cat, price, r_cost, units in _menu_templates_for_concept(tenant.concept):
        db.add(
            MenuItem(
                tenant_id=tenant.id,
                name=m_name,
                category=m_cat,
                price=price,
                recipe_cost=r_cost,
                weekly_units_sold=max(20, int(units * rng.uniform(0.85, 1.15))),
            )
        )

    # 4. 香港餐廳人手與更表（港幣時薪 HK$68–HK$115，含 1 個請假缺口及 OT 紅線樣本）
    staff_specs = [
        ("張家豪", "大廚 / 總廚", 115.0, 44.0, 38.0, "+852-9123-4401"),
        ("李志明", "炒鍋師傅", 92.0, 40.0, 33.5, "+852-9123-4402"),
        ("王偉文", "炒鍋師傅", 90.0, 40.0, 37.5, "+852-9123-4403"),  # 補 6.5h 晚更會觸發 4h OT
        ("陳嘉儀", "樓面侍應", 70.0, 40.0, 26.0, "+852-9123-4404"),
        ("周浩然", "樓面侍應", 68.0, 40.0, 31.0, "+852-9123-4405"),
        ("黃曉嵐", "水吧 / 調酒師", 82.0, 40.0, 35.0, "+852-9123-4406"),
    ]
    staff_objs: list[StaffMember] = []
    for s_name, role, rate, max_h, cur_h, phone in staff_specs:
        sm = StaffMember(
            tenant_id=tenant.id,
            name=s_name,
            role=role,
            hourly_rate=rate,
            max_weekly_hours=max_h,
            hours_scheduled_this_week=cur_h,
            phone=phone,
        )
        db.add(sm)
        staff_objs.append(sm)
    db.flush()

    shift_specs = [
        # Day 0 (今日)
        (today, "午市", "炒鍋師傅", "11:00", "15:30", 4.5, staff_objs[1], "scheduled", ""),
        (today, "午市", "樓面侍應", "11:00", "15:30", 4.5, staff_objs[4], "scheduled", ""),
        (today, "晚市", "大廚 / 總廚", "15:30", "23:00", 7.5, staff_objs[0], "scheduled", ""),
        (today, "晚市", "炒鍋師傅", "16:30", "23:00", 6.5, None, "callout", "員工今早 10:15 臨時請病假，晚市急需補位"),
        (today, "晚市", "樓面侍應", "17:00", "22:30", 5.5, staff_objs[3], "scheduled", ""),
        (today, "晚市", "水吧 / 調酒師", "16:30", "23:00", 6.5, staff_objs[5], "scheduled", ""),
        # Day 1
        (today + timedelta(days=1), "午市", "大廚 / 總廚", "11:00", "15:30", 4.5, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=1), "午市", "樓面侍應", "11:00", "15:30", 4.5, staff_objs[3], "scheduled", ""),
        (today + timedelta(days=1), "晚市", "炒鍋師傅", "16:00", "23:00", 7.0, staff_objs[1], "scheduled", ""),
        (today + timedelta(days=1), "晚市", "樓面侍應", "17:00", "23:00", 6.0, None, "open_gap", "晚市訂座爆滿，需加派兼職樓面"),
        (today + timedelta(days=1), "晚市", "水吧 / 調酒師", "17:00", "23:00", 6.0, staff_objs[5], "scheduled", ""),
        # Day 2
        (today + timedelta(days=2), "午市", "炒鍋師傅", "11:00", "15:30", 4.5, staff_objs[2], "scheduled", ""),
        (today + timedelta(days=2), "晚市", "大廚 / 總廚", "15:30", "23:00", 7.5, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=2), "晚市", "樓面侍應", "17:00", "22:30", 5.5, staff_objs[4], "scheduled", ""),
        (today + timedelta(days=2), "晚市", "水吧 / 調酒師", "17:00", "23:00", 6.0, staff_objs[5], "scheduled", ""),
        # Day 3
        (today + timedelta(days=3), "午市", "樓面侍應", "11:00", "15:30", 4.5, staff_objs[3], "scheduled", ""),
        (today + timedelta(days=3), "晚市", "大廚 / 總廚", "15:30", "23:00", 7.5, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=3), "晚市", "炒鍋師傅", "16:30", "23:00", 6.5, staff_objs[1], "scheduled", ""),
        (today + timedelta(days=3), "晚市", "樓面侍應", "17:00", "22:30", 5.5, staff_objs[4], "scheduled", ""),
        # Day 4
        (today + timedelta(days=4), "午市", "炒鍋師傅", "11:00", "15:30", 4.5, staff_objs[2], "scheduled", ""),
        (today + timedelta(days=4), "晚市", "大廚 / 總廚", "15:30", "23:00", 7.5, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=4), "晚市", "炒鍋師傅", "16:30", "23:00", 6.5, staff_objs[1], "scheduled", ""),
        (today + timedelta(days=4), "晚市", "樓面侍應", "17:00", "22:30", 5.5, staff_objs[3], "scheduled", ""),
        (today + timedelta(days=4), "晚市", "水吧 / 調酒師", "16:30", "23:00", 6.5, staff_objs[5], "scheduled", ""),
        # Day 5 (週末高峰)
        (today + timedelta(days=5), "午市", "大廚 / 總廚", "11:00", "15:30", 4.5, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=5), "午市", "樓面侍應", "11:00", "15:30", 4.5, staff_objs[4], "scheduled", ""),
        (today + timedelta(days=5), "晚市", "炒鍋師傅", "16:00", "23:00", 7.0, staff_objs[2], "scheduled", ""),
        (today + timedelta(days=5), "晚市", "樓面侍應", "17:00", "23:00", 6.0, staff_objs[3], "scheduled", ""),
        (today + timedelta(days=5), "晚市", "水吧 / 調酒師", "16:30", "23:00", 6.5, staff_objs[5], "scheduled", ""),
        # Day 6
        (today + timedelta(days=6), "午市", "炒鍋師傅", "11:00", "15:30", 4.5, staff_objs[1], "scheduled", ""),
        (today + timedelta(days=6), "晚市", "大廚 / 總廚", "15:30", "22:30", 7.0, staff_objs[0], "scheduled", ""),
        (today + timedelta(days=6), "晚市", "樓面侍應", "17:00", "22:30", 5.5, staff_objs[4], "scheduled", ""),
    ]
    for s_date, daypart, role, st, et, hrs, member, status, notes in shift_specs:
        db.add(
            ShiftAssignment(
                tenant_id=tenant.id,
                shift_date=s_date,
                daypart=daypart,
                role=role,
                start_time=st,
                end_time=et,
                hours=hrs,
                staff_member_id=member.id if member else None,
                staff_name=member.name if member else None,
                status=status,
                notes=notes,
            )
        )

    # 5. OpenRice 開飯喇 / Google 地圖 / Instagram 食評 & 今晚 inline 訂座
    reviews_data = [
        (
            "OpenRice 開飯喇",
            "hkfoodie_mandy",
            2,
            "negative",
            "食物水準一向有保證，但星期六晚市第二輪主菜等咗成 35 分鐘，催咗兩次單樓面忙到應接不暇，希望改善繁忙時段出餐速度。",
            "unanswered",
            None,
        ),
        (
            "Google 地圖",
            "Raymond Lo",
            5,
            "positive",
            "同屋企人慶祝生日訂咗房，招牌菜好有鑊氣、服務細心仲主動送長壽麵，性價比喺同區數一數二！",
            "unanswered",
            None,
        ),
        (
            "Instagram",
            "eatwithkaren.hk",
            4,
            "positive",
            "招牌菜式同特調飲品都好高質，環境打卡一流，唯一係週末門口 Walk-in 等位耐少少，建議大家提早用 inline 訂座。",
            "published",
            "多謝 Karen 嘅靚相與支持！我們已開放 inline 網上提早訂座及排隊，下次嚟記得提早留檯呀～",
        ),
    ]
    created_reviews: list[GuestReview] = []
    for plat, author, rating, sent, comment, r_status, r_text in reviews_data:
        rv = GuestReview(
            tenant_id=tenant.id,
            platform=plat,
            author_name=author,
            rating=rating,
            sentiment=sent,
            comment=comment,
            reply_status=r_status,
            reply_text=r_text,
        )
        db.add(rv)
        created_reviews.append(rv)

    reservations_data = [
        ("18:00", "周太（生日晚宴）", 6, True, "VIP 廂房 · 1 位對甲殼類海鮮過敏，需備壽桃／生日牌"),
        ("18:30", "徐先生", 2, False, "靠窗卡位"),
        ("19:00", "熟客 · 宋生一行", 8, True, "高消費熟客 · 自備紅酒兩支（豁免開瓶費）"),
        ("19:30", "何小姐", 4, False, "堅果過敏"),
        ("20:00", "馮先生", 3, False, ""),
        ("20:15", "飲食專欄作家 · K. Tam", 4, True, "重點傳媒試菜檯 · 請總廚親自把關出品"),
    ]
    for slot, g_name, party, vip, notes in reservations_data:
        db.add(
            Reservation(
                tenant_id=tenant.id,
                reservation_date=today,
                slot_time=slot,
                guest_name=g_name,
                party_size=party,
                vip_flag=vip,
                dietary_notes=notes,
                status="confirmed",
            )
        )
    db.flush()

    if include_pending_approvals:
        po_args = {
            "supplier_name": "大昌行食品批發",
            "items": [{"sku": "PRO-101", "quantity": 22}, {"sku": "DAI-401", "quantity": 5}],
            "notes": "開市備貨預警：核心肉類及奶品低於補貨安全線。",
        }
        est_po = round(22 * created_inv[0].unit_cost + 5 * created_inv[6].unit_cost, 2)
        db.add(
            ApprovalRequest(
                tenant_id=tenant.id,
                tool_name="create_supplier_purchase_order",
                domain="inventory",
                risk_level="high_impact",
                title=f"向「大昌行食品批發」發出採購單（HK${est_po:,.2f}）",
                summary=f"叫貨 {created_inv[0].name} 22{created_inv[0].unit}、{created_inv[6].name} 5{created_inv[6].unit}，補回至安全庫存線。",
                policy_reason=f"採購單總額（HK${est_po:,.2f}）超出自動免批額度（HK${tenant.auto_approve_po_limit:,.2f}）。",
                estimated_dollar_impact=est_po,
                arguments_json=po_args,
                idempotency_key=compute_idempotency_key(tenant.id, "create_supplier_purchase_order", po_args),
                status="pending",
            )
        )
        if seed_index < 4:
            rev = created_reviews[0]
            rep_args = {
                "review_id": rev.id,
                "reply_text": (
                    f"{rev.author_name}您好，非常感謝您坦誠嘅意見。星期六晚市主菜等候 35 分鐘確實未達我們嘅服務標準，"
                    f"我們已檢討並增派週末晚市樓面及廚房人手。期待您下次光臨前透過 WhatsApp 聯絡老闆 {tenant.owner_name}，"
                    f"讓我們親自為您安排一頓舒心滿意嘅晚餐！"
                ),
            }
            db.add(
                ApprovalRequest(
                    tenant_id=tenant.id,
                    tool_name="publish_review_reply",
                    domain="guests",
                    risk_level="high_impact",
                    title=f"回覆 {rev.platform} {rev.rating}★ 食評（{rev.author_name}）",
                    summary=f"擬發佈回覆：「{rep_args['reply_text']}」",
                    policy_reason="中差評（2★）對外公開回覆須由老闆審批後方可發佈。",
                    estimated_dollar_impact=0.0,
                    arguments_json=rep_args,
                    idempotency_key=compute_idempotency_key(tenant.id, "publish_review_reply", rep_args),
                    status="pending",
                )
            )

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            actor="創辦人",
            action="獨立餐廳環境初始化",
            domain="platform",
            details_json={"concept": tenant.concept, "pos_provider": tenant.pos_provider},
        )
    )
    db.flush()


def ensure_owner_account(
    db: Session,
    tenant: RestaurantTenant,
    password: str,
) -> UserAccount:
    """為單間餐廳冪等建立唯一綁定的老闆登入帳號。"""
    email = tenant.owner_email.strip().lower()
    existing = db.scalar(select(UserAccount).where(UserAccount.email == email))
    if existing is not None:
        return existing

    account = UserAccount(
        email=email,
        full_name=tenant.owner_name,
        password_hash=hash_password(password),
        role="owner",
        tenant_id=tenant.id,
        active=True,
    )
    db.add(account)
    db.flush()
    return account


def ensure_user_accounts(db: Session, settings: Settings | None = None) -> None:
    """確保創辦人控制台帳號及每間餐廳老闆專屬帳號均已建立。"""
    cfg = settings or get_settings()

    founder_email = cfg.mise_founder_email.strip().lower()
    founder = db.scalar(select(UserAccount).where(UserAccount.email == founder_email))
    if founder is None:
        db.add(
            UserAccount(
                email=founder_email,
                full_name=cfg.mise_founder_name,
                password_hash=hash_password(cfg.mise_founder_password),
                role="founder",
                tenant_id=None,
                active=True,
            )
        )
        db.flush()

    tenants = list(db.scalars(select(RestaurantTenant)).all())
    for t in tenants:
        ensure_owner_account(db, t, cfg.mise_default_owner_password)


def seed_cohort_if_empty(db: Session, settings: Settings | None = None) -> int:
    """若資料庫為空，自動初始化 12 間香港獨立餐廳種子商戶及獨立帳號。"""
    existing = db.scalar(select(func.count()).select_from(RestaurantTenant)) or 0
    if existing > 0:
        ensure_user_accounts(db, settings)
        return 0

    for idx, spec in enumerate(COHORT_RESTAURANTS):
        tenant = RestaurantTenant(
            slug=spec["slug"],
            name=spec["name"],
            owner_name=spec["owner_name"],
            owner_email=spec["owner_email"],
            concept=spec["concept"],
            city=spec["city"],
            timezone="Asia/Hong_Kong",
            seats=spec["seats"],
            pos_provider=spec["pos_provider"],
            target_food_cost_pct=spec["target_food_cost_pct"],
            target_labor_cost_pct=spec["target_labor_cost_pct"],
            target_prime_cost_pct=spec["target_prime_cost_pct"],
            autonomy_mode=spec["autonomy_mode"],
            auto_approve_po_limit=spec["auto_approve_po_limit"],
            monthly_plan_mrr_usd=spec["monthly_plan_mrr_usd"],
            monthly_llm_spend_usd=spec["monthly_llm_spend_usd"],
        )
        db.add(tenant)
        db.flush()
        provision_tenant_sample_data(
            db=db,
            tenant=tenant,
            seed_index=idx,
            stress=spec["stress"],
            include_pending_approvals=(idx < 6),
        )
    ensure_user_accounts(db, settings)
    return len(COHORT_RESTAURANTS)
