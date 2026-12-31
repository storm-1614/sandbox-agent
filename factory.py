"""离线逐季度工厂排产器。

金额单位为 W。季度用 (year, quarter) 表示；本模块不访问平台，也不依赖
simulator.py 的年度聚合假设。公开入口为 ``Factory``、``Line``、``plan``。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Mapping


PRODUCT_BOM = {
    "P1": {"R1": 1},
    "P2": {"R2": 1, "R3": 1},
    "P3": {"R1": 1, "R3": 1, "R4": 1},
    "P4": {"P1": 1, "R1": 1, "R3": 1},
    # P5 先消耗一件 P2 半成品，二次加工另需 R2、R4。
    "P5": {"P2": 1, "R2": 1, "R4": 1},
}
LEAD_TIME = {"R1": 1, "R2": 1, "R3": 2, "R4": 2}
NORMAL_PRICE = {"R1": 10, "R2": 10, "R3": 10, "R4": 10,
                "P1": 20, "P2": 30, "P3": 40, "P4": 50, "P5": 60}
EMERGENCY_PRICE = {k: v * (2 if k.startswith("R") else 3)
                   for k, v in NORMAL_PRICE.items()}


def quarter_index(period: tuple[int, int]) -> int:
    y, q = period
    if y < 1 or q not in range(1, 5):
        raise ValueError(f"季度无效: {period!r}")
    return (y - 1) * 4 + q


def period_from_index(index: int) -> tuple[int, int]:
    if index < 1:
        raise ValueError("季度序号从 1 起")
    return (index - 1) // 4 + 1, (index - 1) % 4 + 1


@dataclass
class Line:
    id: str
    product: str = "P2"
    flexible: bool = False
    available_from: tuple[int, int] = (1, 1)
    busy_until: int = 0
    production_seasons: int = 1


@dataclass(frozen=True)
class MaterialOrder:
    material: str
    quantity: int
    placed: tuple[int, int]
    unit_cost: int = 10

    @property
    def arrival(self) -> tuple[int, int]:
        return period_from_index(quarter_index(self.placed) + LEAD_TIME[self.material])


@dataclass
class Lot:
    product: str
    quantity: int
    completed: tuple[int, int]
    source_line: str
    is_wip: bool = False


@dataclass
class Factory:
    lines: list[Line]
    material_stock: Counter = field(default_factory=Counter)
    product_stock: Counter = field(default_factory=Counter)
    wip: Counter = field(default_factory=Counter)
    orders: list[MaterialOrder] = field(default_factory=list)
    emergency_loss: int = 0
    emergency_spend: int = 0
    log: list[dict] = field(default_factory=list)
    current_index: int = 0
    pending_jobs: list[tuple[int, str]] = field(default_factory=list)

    def schedule(self, assignments: Mapping[tuple[int, int], Mapping[str, str]],
                 horizon: tuple[int, int], *, emergency: bool = False,
                 emergency_events: Mapping[tuple[int, int], Mapping[str, int]] | None = None,
                 deliveries: Mapping[tuple[int, int], Mapping[str, int]] | None = None) -> dict:
        """逐季排产。assignments={period:{line_id: product}}，每条线每季最多一件。

        每个 assignment 启动一件产品，按 ``Line.production_seasons`` 跨季度占线。
        P2/P1 半成品在库存中共享；P4/P5 依 BOM 消耗半成品。原料依 BOM 扣减，
        缺料时只在 emergency=True 才即买即到。也可用 emergency_events 回放已知
        的紧急采购，采购成本与增量损失分别记录。
        """
        end = quarter_index(horizon)
        arrivals = defaultdict(Counter)
        for order in self.orders:
            if order.material not in LEAD_TIME or order.quantity < 0:
                raise ValueError("原料订单无效")
            arrivals[quarter_index(order.arrival)][order.material] += order.quantity
        for line in self.lines:
            if line.production_seasons < 1:
                raise ValueError("生产周期必须至少一季")
            if line.product not in PRODUCT_BOM:
                raise ValueError(f"未知产品: {line.product}")
        assigned_ids = {line.id for line in self.lines}
        if len(assigned_ids) != len(self.lines):
            raise ValueError("产线编号重复")
        for period in (*assignments, *(deliveries or {}), *(emergency_events or {})):
            if not self.current_index < quarter_index(period) <= end:
                raise ValueError("任务超出本次排产范围")
        for period, row in assignments.items():
            quarter_index(period)
            if set(row) - assigned_ids:
                raise ValueError("排产引用了不存在的产线")
            if set(row.values()) - PRODUCT_BOM.keys():
                raise ValueError("排产包含未知产品")

        emergency_events = emergency_events or {}
        deliveries = deliveries or {}
        rejected = []
        for t in range(self.current_index + 1, end + 1):
            period = period_from_index(t)
            self.material_stock.update(arrivals[t])
            for material, qty in emergency_events.get(period, {}).items():
                if material not in EMERGENCY_PRICE or qty < 0:
                    raise ValueError("紧急采购事件无效")
                cost = EMERGENCY_PRICE[material] * qty
                self.emergency_spend += cost
                self.emergency_loss += (EMERGENCY_PRICE[material] - NORMAL_PRICE[material]) * qty
                if material.startswith("P"):
                    self.product_stock[material] += qty
                else:
                    self.material_stock[material] += qty
            completed = Counter()
            due = [(finish, product) for finish, product in self.pending_jobs if finish == t]
            self.pending_jobs = [(finish, product) for finish, product in self.pending_jobs if finish != t]
            completed.update(product for _, product in due)
            # 已完工的在制品于本季投料前入库，可立即供 P4/P5 或交货使用。
            self.product_stock.update(completed)
            row = assignments.get(period, {})
            for line in self.lines:
                target = row.get(line.id)
                if target is None:
                    continue
                if t < quarter_index(line.available_from):
                    rejected.append({"period": period, "line": line.id, "product": target,
                                     "reason": "产线尚未建成"})
                    continue
                if t < line.busy_until:
                    rejected.append({"period": period, "line": line.id, "product": target,
                                     "reason": "产线忙碌至下一季度"})
                    continue
                if target != line.product:
                    if not line.flexible:
                        rejected.append({"period": period, "line": line.id, "product": target,
                                         "reason": "非柔性线不能转产"})
                        continue
                    # 柔性线可在空闲季度转产；转产本身无额外费用。
                    line.product = target
                bom = Counter(PRODUCT_BOM[target])
                # 将 P5 的 P2 投料优先从共享半成品库存取出。
                shortage = {m: n - (self.product_stock[m] if m.startswith("P") else self.material_stock[m])
                            for m, n in bom.items()}
                shortage = {m: n for m, n in shortage.items() if n > 0}
                if shortage and not emergency:
                    rejected.append({"period": period, "line": line.id, "product": target,
                                     "reason": "缺料", "shortage": shortage})
                    continue
                for material, qty in shortage.items():
                    unit = EMERGENCY_PRICE[material]
                    normal = NORMAL_PRICE[material]
                    self.emergency_spend += unit * qty
                    self.emergency_loss += (unit - normal) * qty
                    if material.startswith("P"):
                        self.product_stock[material] += qty
                    else:
                        self.material_stock[material] += qty
                for material, qty in bom.items():
                    if material.startswith("P"):
                        self.product_stock[material] -= qty
                    else:
                        self.material_stock[material] -= qty
                finish = t + line.production_seasons
                self.pending_jobs.append((finish, target))
                line.busy_until = finish
            delivered = Counter()
            delivery_shortage = {}
            for product, qty in deliveries.get(period, {}).items():
                if product not in PRODUCT_BOM or qty < 0:
                    raise ValueError("交货计划无效")
                available = self.product_stock[product]
                if available < qty:
                    delivery_shortage[product] = qty - available
                actual = qty if available >= qty else 0
                self.product_stock[product] -= actual
                delivered[product] = actual
            if delivery_shortage:
                rejected.append({"period": period, "reason": "交货库存不足",
                                 "shortage": delivery_shortage})
            record = {"period": period, "completed": dict(completed),
                      "products": dict(self.product_stock), "materials": dict(self.material_stock),
                      "delivered": dict(delivered),
                      "wip": dict(Counter(product for _, product in self.pending_jobs)),
                      "emergency_spend": self.emergency_spend,
                      "emergency_loss": self.emergency_loss, "rejected": list(rejected)}
            self.log.append(record)
            self.current_index = t
        return {"history": self.log, "product_stock": dict(self.product_stock),
                "material_stock": dict(self.material_stock),
                "wip": dict(Counter(product for _, product in self.pending_jobs)),
                "emergency_spend": self.emergency_spend, "emergency_loss": self.emergency_loss,
                "rejected": rejected}


def plan(lines: Iterable[Line], assignments: Mapping[tuple[int, int], Mapping[str, str]],
         material_orders: Iterable[MaterialOrder] = (), horizon=(2, 4), *,
         initial_material: Mapping[str, int] | None = None,
         initial_products: Mapping[str, int] | None = None,
         emergency: bool = False,
         emergency_events: Mapping[tuple[int, int], Mapping[str, int]] | None = None,
         deliveries: Mapping[tuple[int, int], Mapping[str, int]] | None = None) -> dict:
    """便捷函数：从初始库存构造一次排产并返回逐季结果。"""
    factory = Factory(list(lines), Counter(initial_material or {}), Counter(initial_products or {}),
                      orders=list(material_orders))
    return factory.schedule(assignments, horizon, emergency=emergency,
                            emergency_events=emergency_events, deliveries=deliveries)
