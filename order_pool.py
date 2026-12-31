"""离线订单池与轻量选单估计器。金额单位为万元。"""
import csv
import os
import random
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class Order:
    market: str
    qty: int
    value: int
    due: int
    lag: int
    iso: int = 0
    row: int = 0

    def __post_init__(self):
        if self.qty <= 0 or self.value <= 0 or not 1 <= self.due <= 4 or not 0 <= self.lag <= 4:
            raise ValueError("订单数量、金额、交期或账期无效")
        if self.iso not in (0, 1, 2, 3):
            raise ValueError("ISO 位掩码无效")


MARKETS = ("本地", "区域", "国内", "亚洲", "国际")
ISO_BITS = {"无": 0, "ISO9": 1, "ISO14000": 2, "ISO9+ISO14000": 3}


def _demo_orders():
    """确定性生成演示数据。仅为展示选单算法，不代表真实需求或价格。"""
    rng = random.Random(42)
    row = 0
    for year in range(2, 7):
        for p in range(1, 6):
            for i, market in enumerate(MARKETS):
                for j in range(24):
                    row += 1
                    qty = rng.randint(1, 4)
                    price = 20 * (p + 1) + 3 * i + rng.randint(-12, 12)
                    lag = rng.randint(0, 4)
                    if j % 8 == 0:
                        price, lag = price * 2 // 3, 4
                    iso = 0 if year == 2 or j < 15 else 1 + j % 3
                    yield (year, p, market), Order(market, qty, qty * price,
                                                  rng.randint(1, 4), lag, iso, row)


def _read_orders(path):
    fields = {"年份", "产品", "市场", "数量", "总价", "交货期", "账期", "ISO"}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not fields.issubset(reader.fieldnames or ()):
            raise ValueError("订单 CSV 缺少必要字段")
        for row, r in enumerate(reader, start=2):
            try:
                year, product, market = int(r["年份"]), r["产品"], r["市场"]
                if year not in range(2, 7) or product not in ("P1", "P2", "P3", "P4", "P5"):
                    raise ValueError("年份或产品无效")
                if market not in MARKETS:
                    raise ValueError("市场无效")
                order = Order(market, int(r["数量"]), int(r["总价"]),
                              int(r["交货期"]), int(r["账期"]), ISO_BITS[r["ISO"]], row)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"订单 CSV 第 {row} 条记录无效（含表头）") from exc
            yield (year, int(product[1:]), market), order


@lru_cache(maxsize=1)
def pool():
    """默认使用合成数据。可在启动前设置 SANDBOX_ORDERS_CSV。"""
    path = os.environ.get("SANDBOX_ORDERS_CSV")
    data = {}
    for key, order in (_read_orders(path) if path else _demo_orders()):
        data.setdefault(key, []).append(order)
    if not data:
        raise ValueError("订单 CSV 为空")
    return {k: tuple(v) for k, v in data.items()}


@lru_cache(maxsize=1)
def forecast():
    """按年份、产品和市场返回加权均价、需求量与订单张数。"""
    data = {}
    for key, orders in pool().items():
        demand = sum(o.qty for o in orders)
        data[key] = sum(o.value for o in orders) / demand, demand, len(orders)
    return data


def select(orders, capacity, cost):
    """按交期排序的 0/1 背包，兼容 simulator.select。"""
    dp = {0: (0, [])}
    for order in sorted(orders, key=lambda o: o.due):
        gain = order.value * (1000 - 25 * order.lag) - 1000 * cost * order.qty
        for used, (score, taken) in tuple(dp.items()):
            n = used + order.qty
            if n <= capacity[order.due - 1] and score + gain > dp.get(n, (0,))[0]:
                dp[n] = score + gain, taken + [order]
    return max(dp.values(), key=lambda x: x[0])[1]


def _chances(ad):
    return max(0, (int(ad) - 10) // 20 + 1) if ad >= 10 else 0


def _gain(order, cost):
    return order.value * (1000 - 25 * order.lag) - 1000 * cost * order.qty


def _fits(order, remaining):
    return all(q >= order.qty for q in remaining[order.due - 1:])


def _take_best(orders, remaining, cost):
    """取当前可按交期累计产能完成的正收益订单，并扣减后续季度余量。"""
    best = None
    best_gain = 0
    for order in orders:
        gain = _gain(order, cost)
        if gain > best_gain and _fits(order, remaining):
            best, best_gain = order, gain
    if best is not None:
        orders.remove(best)
        for i in range(best.due - 1, 4):
            remaining[i] -= best.qty
    return best


def _compete_market(orders, market, ad, our_total, our_rank, early, chance_count,
                    seed, year, p, scenario, remaining, cost):
    """显式滚动队列。每个对手每回合拿走仍可见的最高毛利单。"""
    rng = random.Random(f"{seed}/{year}/{p}/{market}/{scenario}")
    strong = scenario == "强竞争"
    rivals = rng.randint(8, 16) if strong else rng.randint(4, 9)
    base_bids = (10, 11, 20, 30, 31, 50, 70, 90) if strong else (10, 11, 20, 30, 31)
    if our_rank is None:
        our_rank = 1 if year <= 2 else (rivals + 2) // 2
    players = [(0, int(ad), int(our_total), int(our_rank if our_rank is not None else 999),
                0 if early else 100001, chance_count)]
    for i in range(rivals):
        bid = rng.choice(base_bids)
        other = rng.choice(base_bids) + rng.choice(base_bids) if strong else rng.choice((0, 10, 20, 30))
        rank = 1 if year <= 2 else rng.randint(1, rivals + 1)
        stamp = rng.randrange(2, 100000)
        players.append((i + 1, bid, bid + other, rank, stamp, _chances(bid)))
    # 广告额、市场总广告额降序；销售名次、投放时间升序。
    players.sort(key=lambda x: (-x[1], -x[2], x[3], x[4]))
    queue = deque((player, turns) for player, _, _, _, _, turns in players if turns)
    ranked_orders = sorted(orders, key=lambda o: _gain(o, cost), reverse=True)
    taken = [False] * len(ranked_orders)
    rival_cursor = 0
    ours = []
    while queue and rival_cursor < len(ranked_orders):
        player, turns = queue.popleft()
        if player == 0:
            chosen = None
            for i, order in enumerate(ranked_orders):
                if not taken[i] and _gain(order, cost)>0 and _fits(order, remaining):
                    chosen = order
                    taken[i] = True
                    for j in range(order.due - 1, 4):
                        remaining[j] -= order.qty
                    break
            if chosen is None:  # 放弃后退出队列
                continue
            ours.append(chosen)
        else:
            # 对手订单池看作不受我方产能约束，挑走最有吸引力的一单。
            while rival_cursor < len(ranked_orders) and taken[rival_cursor]:
                rival_cursor += 1
            if rival_cursor >= len(ranked_orders):
                break
            taken[rival_cursor] = True
            rival_cursor += 1
        if turns > 1:
            queue.append((player, turns - 1))
    return ours


def pick(year, p, ads, iso, seed, scenario, capacity, cost, actual=None,
         totals=None, ranks=None, early=True):
    """筛选并按交期产能选单；actual 表示当年我方真实到手订单。"""
    if scenario not in ("常规", "无单", "次年无单", "强竞争", "低价长账期"):
        raise ValueError("未知情景")
    if actual is None and (scenario == "无单" or (scenario == "次年无单" and year == 2)):
        return []
    remaining = list(capacity)
    chosen = []
    for market, ad in ads.items():
        chances = _chances(ad)
        if not chances:
            continue
        eligible = [o for o in (actual if actual is not None else pool().get((year, p, market), ()))
                    if o.market == market and (o.iso & ~iso) == 0]
        if scenario == "低价长账期" and actual is None:
            avg = forecast().get((year, p, market), (0, 0, 0))[0]
            eligible = [o for o in eligible if o.lag >= 3 and o.value / o.qty <= avg * .85]
        if actual is not None:
            # 实际订单不做竞争抽样；我方每回合从未选订单中贪心挑最优。
            for _ in range(chances):
                order = _take_best(eligible, remaining, cost)
                if order is None:
                    break
                chosen.append(order)
        else:
            ours_total = (totals or {}).get(market, int(ad))
            # 第一次竞单前默认同为首年销售；后续无实测排名时取中位。
            rank = (ranks or {}).get(market)
            chosen.extend(_compete_market(eligible, market, ad, ours_total, rank, early,
                                          chances, seed, year, p, scenario,
                                          remaining, cost))
    return sorted(chosen, key=lambda o: o.due)



def rank_visible(fair, free, iso_mask, allowed_markets):
    """按公开页快照逐单比较。free 是扣除已签单、共享半成品和原料限制后的累计可交量。
    这是互斥备选，每次成交都要回读并重算 free，不能将各行同时累加。
    """
    if not fair.get("ok") or iso_mask not in range(4):
        raise ValueError("公开订单或认证状态不可用")
    result = []
    for market in fair["markets"].values():
        if market["status"] != 1 or market["market_id"] not in allowed_markets:
            continue
        for raw in market["orders"]:
            p = int(raw["productId"])
            if p != market["product_id"] or raw["marketId"] != market["market_id"]:
                continue
            if p not in range(1, 6):
                raise ValueError("产品不明")
            cap = free.get(p, (0,)*4)
            if len(cap) != 4 or min(cap) < 0:
                raise ValueError("需提供四季净可交量")
            o = Order(market["market"], int(raw["num"]), int(raw["amount"]),
                      int(raw["deliveryPeriod"]), int(raw["receivablePeriod"]), int(raw["iso"]))
            # 必须保证此后所有季度已签合同也能交货。
            earliest = next((i+1 for i in range(o.due) if min(cap[i:]) >= o.qty), None)
            gap = max(0, o.qty-min(cap[o.due-1:]))
            margin = round(_gain(o, 10*(p+1))/1000/o.qty, 2)
            result.append(dict(编号=raw["orderNo"], 平台订单ID=raw["id"],
                               可履约=bool(earliest and not o.iso & ~iso_mask),
                               轮到我方=market["is_our_turn"], 资质缺口=o.iso & ~iso_mask,
                               交付缺口=gap, 最早交季=earliest,
                               到账季序=earliest+o.lag if earliest else None,
                               折后单件毛利=margin, 每加工季毛利=round(margin/(1+(p>=4)),2)))
    return sorted(result, key=lambda x: (not x["可履约"], -x["每加工季毛利"],
                                          x["到账季序"] or 99, x["平台订单ID"]))
