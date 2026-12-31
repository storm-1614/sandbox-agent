"""六年离线模型。金额单位 W，年、季从 1 起。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations_with_replacement

from loan_rules import loan_for_gap, loan_interest, valid_principal
from order_pool import Order, forecast, pick, pool, select

BOM = {1:(1,0,0,0), 2:(0,1,1,0), 3:(1,0,1,1),
       4:(2,0,1,0), 5:(0,2,1,1)}
# 造价、安装期、生产期、维护、年折旧、折旧年限、分值
LINES = {"手工":(20,0,2,5,5,3,0), "自动":(100,2,1,20,15,5,8),
         "柔性":(135,3,1,20,18,5,12), "租赁":(0,0,1,60,0,0,0)}
MARKETS = {"本地":1,"区域":1,"国内":2,"亚洲":3,"国际":4}
# 容量 -> 年租、买价、分值
HOUSE = {3:(20,200,5),4:(25,360,7),6:(40,600,12)}
ISO = {1:10, 2:20}
SCENARIOS = ("常规","强竞争","低价长账期","次年无单","无单")


def stages(p):
    return 1 + (p >= 4)


def products(p):
    return {p-3,p} if p >= 4 else {p}


def duration(p):
    return 2 if p == 1 else 3


def income_tax(profit, retained, continuing):
    """首次或亏损后重算，连续盈利只计本年。"""
    base = profit if continuing else profit + retained
    if profit <= 0 or base <= 0:
        return 0, False
    return (base + 2)//4, True


@dataclass(frozen=True)
class Plan:
    p: int = 2
    line: str = "手工"
    groups: int = 3
    ad: int = 10
    markets: tuple = ("区域","本地")
    loan: int = 0
    iso: bool = False
    defensive: bool = True
    # (年份, 产品号, 线型, 组数)，新产能下一年排产；首年混搭也允许 y=1
    expansion: tuple = ()
    terminal: bool = False
    iso_mask: int = 0
    early: bool = True
    # 独立研发计划 (年份, 产品)，与新增产线所需研发去重
    research: tuple = ()
    # 租满一年后，在指定年初尝试将最初厂房转为自有。
    convert_year: int = 0
    # 首年租用厂房规模（0 表示按首年产线容量自动选择）；允许明确租大厂留位。
    house_size: int = 0
    # 第 3、4 年年初新增 3 年期长贷（续借/扩张）。0 表示不借。
    loan_y3: int = 0
    loan_y4: int = 0
    # 短贷计划：(年份, 季度, 金额)，金额至少 10W，次年同季还本付息。
    short: tuple = ()

    def __post_init__(self):
        # JSON 回放时列表会替代元组，这里统一规范化以保持可哈希、可比较。
        object.__setattr__(self,"markets",tuple(self.markets))
        object.__setattr__(self,"expansion",tuple(tuple(x) for x in self.expansion))
        object.__setattr__(self,"research",tuple(tuple(x) for x in self.research))
        object.__setattr__(self,"short",tuple(tuple(x) for x in self.short))
        if self.convert_year not in (0,2,3,4,5,6):
            raise ValueError("租转买年份不合法")
        if self.house_size not in (0,3,4,6):
            raise ValueError("首年厂房规模不合法")
        for y,p,line,n in [(1,self.p,self.line,self.groups), *self.expansion]:
            if not 1 <= y <= 5 or p not in BOM or line not in LINES or not 1 <= n*stages(p) <= 6:
                raise ValueError("无效年份、产品、线型或容量")
            if p >= 4 and line == "手工":
                raise ValueError("复合产品无法在年内完成")
        if self.house_size and self.groups*stages(self.p) > self.house_size:
            raise ValueError("首年厂房容量不足")
        if any(y < 1 for y,*_ in self.expansion) or any(p not in BOM or not 1<=y<=6 for y,p in self.research):
            raise ValueError("扩产或研发时间错误")
        if not self.markets or len(set(self.markets)) != len(self.markets) or set(self.markets)-MARKETS.keys():
            raise ValueError("市场配置错误")
        if (self.ad < 10 or any(type(n) is not int or (n != 0 and not valid_principal(n))
                               for n in (self.loan, self.loan_y3, self.loan_y4))
                or self.loan > 1950
                or self.iso_mask not in range(4)):
            raise ValueError("广告、认证或长贷不合规")
        seen_short = set()
        for item in self.short:
            if not isinstance(item, tuple) or len(item) != 3:
                raise ValueError("短贷计划格式错误")
            y,q,amount = item
            if not (1 <= y <= 6 and 1 <= q <= 4 and valid_principal(amount)
                    and (y != 1 or amount <= 1950)):
                raise ValueError("短贷计划不合规")
            if (y,q) in seen_short:
                raise ValueError("同一季度短贷计划重复")
            seen_short.add((y,q))


@dataclass(frozen=True)
class Batch:
    year: int
    p: int
    line: str
    n: int

    @property
    def count(self):
        return self.n * stages(self.p)

    def slots(self):
        cycle = LINES[self.line][2]
        for start in range(1,5-cycle*stages(self.p),cycle):
            yield start + cycle*stages(self.p), start, self.n

    def value(self, year):
        price,_,_,_,dep,life,_ = LINES[self.line]
        return self.count*(price-min(year-self.year,life)*dep)


@lru_cache(None)
def house_choices(limit):
    return [hs for i in range(limit+1) for hs in combinations_with_replacement(HOUSE,i)]


@lru_cache(None)
def factory_options(rooms):
    """终局可选的空厂购买/加租组合，返回未支配前沿。

    元素为 (现金成本, 新增空位, 厂房潜力分, 权益变化, 购买列表, 加租列表)。
    """
    modes = tuple((h, mode) for h in HOUSE for mode in ("买", "租"))
    raw = []
    for i in range(rooms+1):
        for combo in combinations_with_replacement(modes, i):
            buys = tuple(sorted(h for h,m in combo if m=="买"))
            rents = tuple(sorted(h for h,m in combo if m=="租"))
            cost = sum(HOUSE[h][1] for h in buys) + sum(HOUSE[h][0] for h in rents)
            slots = sum(buys) + sum(rents)
            pot = sum(HOUSE[h][2] for h in buys)
            eq = -sum(HOUSE[h][0] for h in rents)
            raw.append((cost, slots, pot, eq, buys, rents))
    unique = {}
    for row in raw:
        unique.setdefault(row[:4], row)
    rows = list(unique.values())
    kept = []
    for i,row in enumerate(rows):
        c,s,po,eq,*_ = row
        dominated = False
        for j,other in enumerate(rows):
            if i == j:
                continue
            c2,s2,po2,eq2,*_ = other
            if c2 <= c and s2 >= s and po2 >= po and eq2 >= eq and (c2,s2,po2,eq2) != (c,s,po,eq):
                dominated = True
                break
        if not dominated:
            kept.append(row)
    kept.sort(key=lambda x: (x[0], -x[1], -x[2]))
    return tuple(kept)


def terminal_choice(budget, free, rooms, equity, potential, missing):
    """联合枚举终局补研发、买/租厂房、新建自动/柔性线，最大化估计总成绩。

    missing 为 (产品号, 研发总成本) 列表，研发按成本升序优先；每补一个产品 +10 潜力。
    返回 (factory_row, research_tuple, auto, flex)。
    """
    research = sorted(missing, key=lambda x: (x[1], x[0]))
    best_score = equity*(100+potential)
    best = (factory_options(rooms)[0], (), 0, 0)
    for row in factory_options(rooms):
        cost_f, slots_f, pot_f, eq_f, *_ = row
        if cost_f > budget:
            continue
        rem = budget - cost_f
        E = equity + eq_f
        P = potential + pot_f
        rc = 0
        for k in range(len(research)+1):
            if k:
                rc += research[k-1][1]
            if rc > rem:
                break
            E2 = E - rc
            P2 = P + 10*k
            slots = free + slots_f
            max_n = min(slots, (rem-rc)//120)
            for n in range(max_n+1):
                flex = min(n, (rem-rc-120*n)//35)
                score = (E2-20*n)*(100+P2+8*n+4*flex)
                if score > best_score:
                    best_score = score
                    best = (row, tuple(p for p,_ in research[:k]), n-flex, flex)
    return best


def simulate(plan, seed=0, scenario="常规", trace=False, actual=None):
    """actual[年] 可用订单列表覆盖主产品，或传 {产品号: 订单列表}。"""
    if scenario not in SCENARIOS:
        raise ValueError("未知情景")
    cash = low = equity = 650
    debt = tax = potential = sold = defaults = 0
    continuing = stopped = False
    failure = low_at = None
    repay_cash = None
    ar = [0]*30
    stock = [0]*4
    inbound = [0]*4
    history, annual, batches, houses, house_born = [], [], [], [], []
    owned, known = set(), set()
    long_loans = []   # (本金, 起始年, 到期年)
    short_items = []  # {"principal", "due_year", "due_q"}
    progress = Counter()
    target_iso = 3 if plan.iso else plan.iso_mask
    mask = 0
    for year in range(1,7):
        opening, before_sales = equity, sold
        events, actions = [], []
        ads, todo = {}, {}
        jobs, finish = defaultdict(list), defaultdict(Counter)
        inventory = Counter()
        rd = set()
        dev = {}
        slots = defaultdict(list)
        for b in batches:
            slots[b.p].extend(b.slots())
        for q in range(1,5):
            t = (year-1)*4+q
            events = []

            def book(name, amount=0, profit=0):
                nonlocal cash,equity,low,failure,low_at
                cash += amount
                equity += profit
                if cash < low:
                    low,low_at = cash, f"Y{year}Q{q} {name}"
                if failure is None and min(cash,equity)<0:
                    failure = f"第{year}年{q}季 {name} " + ("现金断流" if cash<0 else "权益为负")
                if trace:
                    events.append((name,amount,profit))

            def expense(name, amount):
                if amount:
                    book(name,-amount,-amount)

            def maintenance():
                return sum(b.count*LINES[b.line][3] for b in batches)

            def rent():
                return sum(HOUSE[h][0] for i,h in enumerate(houses) if i not in owned)

            def buy(h):
                nonlocal potential
                potential += HOUSE[h][2]
                owned.add(len(houses))
                houses.append(h)
                house_born.append(year)
                book(f"购厂{h}位",-HOUSE[h][1])
                actions.append(f"买{h}位厂")

            def borrow_shorts():
                nonlocal debt
                for sy,sq,raw in plan.short:
                    if sy != year or sq != q:
                        continue
                    amount = loan_for_gap(raw, 3*opening-debt)
                    if amount <= 0:
                        continue
                    debt += amount
                    short_items.append(dict(principal=amount,due_year=year+1,due_q=q))
                    book("短贷",amount)
                    actions.append(f"短贷{amount}")

            # 季度初：先偿还到期的短贷本息。
            for item in [x for x in short_items if x["due_year"]==year and x["due_q"]==q]:
                interest = loan_interest(item["principal"])
                book("短贷还本付息",-(item["principal"]+interest),-interest)
                debt -= item["principal"]
                short_items.remove(item)

            if q == 1:
                if year == 1:
                    if plan.loan:
                        debt += plan.loan
                        long_loans.append((plan.loan,1,4))
                        book("三年长贷",plan.loan)
                        actions.append(f"长贷{plan.loan}")
                    initial_house = plan.house_size or next(h for h in HOUSE if h>=plan.groups*stages(plan.p))
                    houses.append(initial_house)
                    house_born.append(1)
                    batches.append(Batch(1,plan.p,plan.line,plan.groups))
                    rd.update(products(plan.p))
                    actions.append(f"租{houses[0]}位厂 P{plan.p} {plan.line}×{plan.groups}组")
                else:
                    book("缴纳上年所得税",-tax)
                    interest = loan_interest(sum(p for p,start,due in long_loans if start < year <= due), long=True)
                    expense("利息",interest)
                    due_loans = [x for x in long_loans if x[2] == year]
                    if due_loans:
                        principal = sum(x[0] for x in due_loans)
                        book("还本",-principal)
                        debt -= principal
                        long_loans = [x for x in long_loans if x[2] != year]
                        actions.append(f"还本{principal}")
                    if year == 4:
                        repay_cash = cash
                if year == 3 and plan.loan_y3:
                    amount = loan_for_gap(plan.loan_y3, 3*opening-debt)
                    if amount:
                        debt += amount
                        long_loans.append((amount,year,year+3))
                        book("三年长贷",amount)
                        actions.append(f"长贷{amount}")
                if year == 4 and plan.loan_y4:
                    amount = loan_for_gap(plan.loan_y4, 3*opening-debt)
                    if amount:
                        debt += amount
                        long_loans.append((amount,year,year+3))
                        book("三年长贷",amount)
                        actions.append(f"长贷{amount}")
                borrow_shorts()
                if year==plan.convert_year and houses and cash>=HOUSE[houses[0]][1]+debt+maintenance()+10*sum(inbound)+180:
                    owned.add(0)
                    book("租转买",-HOUSE[houses[0]][1])
                    actions.append(f"转买{houses[0]}位厂")
                    potential += HOUSE[houses[0]][2]
                expense("厂房租金",rent())
                if not stopped:
                    for m in plan.markets:
                        if progress[m]<MARKETS[m]:
                            dev[m] = 10
                    for bit,fee in ISO.items():
                        if not mask & bit and (year<6 or progress[bit]) and (target_iso & bit or (plan.terminal and year>=5 and
                                (progress[bit] or cash>500))):
                            dev[bit] = fee
                due_next = sum(p for p,start,due in long_loans if due == year+1) if year < 6 else 0
                reserve_next_int = loan_interest(sum(p for p,start,due in long_loans
                                                    if start <= year < due), long=True) if year < 6 else 0
                fixed = 40+maintenance()+sum(dev.values())+10*sum(inbound)+30
                if due_next:
                    fixed += reserve_next_int
                # 不以本年未交付的销售收入支付广告或加工。
                budget = cash-fixed
                supply = [a+b for a,b in zip(stock,inbound)]
                caps = {}
                override = (actual or {}).get(year)
                for p in sorted(slots,reverse=True):
                    kits = min(supply[i]//v for i,v in enumerate(BOM[p]) if v)
                    active = [m for m in plan.markets if progress[m]>=MARKETS[m]
                              and ((year,p,m) in pool() or override is not None)]
                    active.sort(key=lambda m:-forecast().get((year,p,m),(0,))[0])
                    if not kits or not active or budget < plan.ad+10*stages(p):
                        continue
                    k = min(kits,(budget-plan.ad)//(10*stages(p)),sum(n for _,_,n in slots[p]))
                    capacity = [min(k,sum(n for d,_,n in slots[p] if d<=i)) for i in range(1,5)]
                    limit = min(3, (budget-k*10*stages(p))//plan.ad)
                    ads[p] = {m:plan.ad for m in active[:limit]}
                    caps[p] = capacity
                    budget -= k*10*stages(p)+sum(ads[p].values())
                    for i,v in enumerate(BOM[p]):
                        supply[i] -= k*v
                    for m,a in ads[p].items():
                        expense(f"{m} P{p}广告",a)
                totals = Counter()
                for row in ads.values():
                    totals.update(row)
                for p,row in ads.items():
                    chosen = override.get(p,[]) if isinstance(override,dict) else override if p==plan.p else None
                    todo[p] = pick(year,p,row,mask,seed,scenario,caps[p],10*(p+1),chosen,
                                   totals=totals,early=plan.early)
                    left = sum(o.qty for o in todo[p])
                    book(f"P{p}选单 "+str([o.row for o in todo[p]]))
                    for due,start,n in sorted(slots[p]):
                        if not left:
                            break
                        count = min(n,left)
                        jobs[start].append((p,count,False))
                        if p>=4:
                            jobs[start+1].append((p,count,True))
                        finish[due][p] += count
                        left -= count
                # 订货会已结束，若没有接到任何订单，不再投入本年可中断项目。
                idle = year>1 and not any(todo.values())
                if idle and year<6:
                    dev.clear()
                free = sum(houses)-sum(b.count for b in batches)
                for y,p,line,n in plan.expansion:
                    if y!=year or stopped or idle:
                        continue
                    b = Batch(y,p,line,n)
                    extra = next((h for h in HOUSE if h>=b.count-free),0) if b.count>free else 0
                    if extra and len(houses)>=4:
                        continue
                    cost = b.count*(LINES[line][0]+LINES[line][3]) + (HOUSE[extra][0] if extra else 0)
                    cost += sum(duration(x)*10 for x in products(p)-known-rd)
                    if budget < cost+40 or equity < 300:
                        continue
                    budget -= cost
                    if extra:
                        houses.append(extra)
                        house_born.append(year)
                        expense("扩租",HOUSE[extra][0])
                        actions.append(f"租{extra}位厂")
                    free += extra-b.count
                    batches.append(b)
                    rd.update(products(p)-known)
                    actions.append(f"P{p} {line}×{n}组")
                for y,p in plan.research:
                    new = products(p)-rd-known
                    cost = sum(duration(x)*10 for x in new)
                    if y==year and not stopped and budget>=cost:
                        rd.update(new)
                        budget -= cost
                if year==6 and plan.terminal and not stopped:
                    # 1) 出售不承担第六年订单的 0 分手动线，腾出空位并回收残值。
                    for p in sorted({b.p for b in batches if b.line=="手工"}):
                        manual = [b for b in batches if b.line=="手工" and b.p==p]
                        manual_total = sum(b.count for b in manual)
                        if not manual_total:
                            continue
                        orders = todo.get(p,[])
                        feasible = True
                        needed = 0
                        for d in range(1,5):
                            demand = sum(o.qty for o in orders if o.due<=d)
                            non_cap = sum(cnt for b in batches if b.p==p and b.line!="手工"
                                          for due,_,cnt in b.slots() if due<=d)
                            gap = demand-non_cap
                            if gap > 0:
                                if d < 3:
                                    feasible = False
                                else:
                                    needed = max(needed,gap)
                        if not feasible:
                            continue
                        sellable = min(manual_total, max(0,manual_total-needed))
                        if sellable <= 0:
                            continue
                        for b in sorted(manual, key=lambda b: b.value(year)/b.count):
                            if sellable <= 0:
                                break
                            price,_,_,_,dep,life,points = LINES[b.line]
                            unit_value = price-min(year-b.year,life)*dep
                            salvage = price-dep*life
                            if salvage + LINES[b.line][3] < unit_value:
                                continue
                            k = min(sellable,b.n)
                            if k <= 0:
                                continue
                            book("出售手工线",salvage*k,(salvage-unit_value)*k)
                            potential -= points*k
                            budget += salvage*k + LINES[b.line][3]*k
                            if k == b.n:
                                batches.remove(b)
                            else:
                                batches[batches.index(b)] = Batch(b.year,b.p,b.line,b.n-k)
                            actions.append(f"出售手工线×{k}")
                            sellable -= k
                    free = sum(houses)-sum(b.count for b in batches)
                    missing = [(p,duration(p)*10) for p in range(1,6) if p not in known|rd]
                    row,chosen_research,auto,flex = terminal_choice(
                        budget,free,4-len(houses),equity,potential,missing)
                    _,_,_,_,buys,rents = row
                    for h in buys:
                        buy(h)
                        budget -= HOUSE[h][1]
                    for h in rents:
                        houses.append(h)
                        house_born.append(6)
                        expense(f"加租{h}位厂",HOUSE[h][0])
                        budget -= HOUSE[h][0]
                        actions.append(f"加租{h}位厂")
                    if chosen_research:
                        rd.update(chosen_research)
                        budget -= sum(duration(p)*10 for p in chosen_research)
                    for line,n in (("自动",auto),("柔性",flex)):
                        if n:
                            batches.append(Batch(6,1,line,n))
                            budget -= n*(LINES[line][0]+LINES[line][3])
                            actions.append(f"冲分{line}×{n}")
                if rd:
                    actions.append("研发"+"/".join(f"P{p}" for p in sorted(rd)))
                if any(inbound):
                    book(f"原料到货{inbound}",-10*sum(inbound))
                    stock = [a+b for a,b in zip(stock,inbound)]
                    inbound = [0]*4
            else:
                borrow_shorts()
            if ar[t]:
                book("应收回款",ar[t])
            for b in batches:
                if b.year==year:
                    price,install,_,_,_,_,points = LINES[b.line]
                    if q<=max(1,install):
                        book(f"{b.count}条{b.line}线投资",-b.count*price//max(1,install))
                    if q==max(1,install):
                        potential += points*b.count
            for p in sorted(rd):
                if q<=duration(p):
                    expense(f"P{p}研发",10)
                if q==duration(p):
                    known.add(p)
                    potential += 10
            inventory.update(finish[q])
            for p,n,second in jobs[q]:
                if not second:
                    stock = [a-v*n for a,v in zip(stock,BOM[p])]
                    assert min(stock)>=0 and products(p)<=known
                label = f"P{p}二次加工" if second else f"P{p-3 if p>=4 else p}开工"
                book(f"{label}{n}件",-10*n)
            for p,orders in todo.items():
                for o in orders[:]:
                    if inventory[p]>=o.qty:
                        inventory[p] -= o.qty
                        sold += o.qty
                        if o.lag:
                            ar[t+o.lag] += o.value
                        book(f"{o.market}交货{o.qty}件 账期{o.lag}季",
                             0 if o.lag else o.value,o.value-10*(p+1)*o.qty)
                    elif q>=o.due:
                        defaults += 1
                        expense("违约",(o.value+2)//5)
                    else:
                        break
                    orders.remove(o)
            required = 10
            if q==4:
                required += maintenance()+sum(dev.values())
                if year<6:
                    required += rent()+reserve_next_int
                    required += 40+maintenance()+sum(dev.values())+plan.ad+20*sum(inbound)+income_tax(equity-opening,opening-650,continuing)[0]+30
            for lag,denom in ((1,10),(3,8)):
                amount = sum(ar[t+lag:t+lag+2])
                if amount and cash<required:
                    fee = (amount+denom-1)//denom
                    ar[t+lag:t+lag+2] = [0,0]
                    book(f"贴现{lag}至{lag+1}季",amount-fee,-fee)
            expense("管理费",10)
            if q==3 and year<6 and not stopped and not (idle and year==2):
                # 已签合同尚未投产的用料不计为余料。
                spare = stock[:]
                for p,n,second in jobs[4]:
                    if not second:
                        spare = [a-v*n for a,v in zip(spare,BOM[p])]
                fixed = 10+maintenance()+sum(dev.values())+rent()+40+maintenance()+plan.ad+30+reserve_next_int
                fixed += income_tax(equity-opening,opening-650,continuing)[0]
                # 已签且产能锁定的 Q4 合同，按最差贴现净额估计可用款。
                committed = sum(o.value for orders in todo.values() for o in orders)
                money = cash-fixed + (sum(ar[t+1:])+committed)*7//8 - (committed+3)//4
                need = [0]*4
                for b in sorted(batches,key=lambda b:-b.p):
                    if not any((year+1,b.p,m) in pool() and progress[m]+(m in dev)>=MARKETS[m] for m in plan.markets):
                        continue
                    for _ in range(sum(n for _,_,n in b.slots())):
                        trial = [a+v for a,v in zip(need,BOM[b.p])]
                        order = [max(0,v-a) for v,a in zip(trial,spare)]
                        if 10*(sum(order)+stages(b.p))>money:
                            break
                        money -= 10*stages(b.p)
                        need,inbound = trial,order
                book(f"预订R3、R4 {inbound[2:]}")
            if q==4:
                expense("维护",maintenance())
                expense("市场与认证",sum(dev.values()))
                for key in dev:
                    progress[key] += 1
                    if progress[key]==MARKETS.get(key,2):
                        potential += 10
                        if key in ISO:
                            mask |= key
                for b in batches:
                    if 1<=year-b.year<=LINES[b.line][5]:
                        book("折旧",0,-LINES[b.line][4]*b.count)
                # 连续经营无望时缩表，保留还本与管理费。不能撤销已订的 R3/R4。
                if year>=2 and year<6 and not stopped and sold==before_sales and (
                        year==2 or cash < debt+3*(40+rent()+maintenance())+100 or plan.defensive):
                    for b in batches:
                        price,_,_,_,dep,life,points = LINES[b.line]
                        salvage = (-80 if b.line=="租赁" else price-dep*life)*b.count
                        book("出售产线",salvage,salvage-b.value(year))
                        potential -= points*b.count
                    batches.clear()
                    # 保留已购买厂房，不虚构立即按原价变现。
                    new_houses,new_born,new_owned = [],[],set()
                    for i,h in enumerate(houses):
                        if i in owned:
                            new_owned.add(len(new_houses))
                            new_houses.append(h)
                            new_born.append(house_born[i])
                    houses[:],house_born[:] = new_houses,new_born
                    owned.clear()
                    owned.update(new_owned)
                    stopped = True
                    actions.append("卖线退租，停止新增经营")
                    inbound[:2] = [0,0]
                if year<6:
                    book(f"预订R1、R2 {inbound[:2]}")
                if (stopped or cash<required) and any(stock):
                    book("拍卖闲置原料",8*sum(stock),-2*sum(stock))
                    stock = [0]*4
                tax,continuing = income_tax(equity-opening,opening-650,continuing)
                book("计提所得税",0,-tax)
                if year==6 and not stopped:
                    # 终局可用剩余现金租转买及购入空厂，最多四间。
                    choices = [(0,(),())]
                    for bits in range(1<<len(houses)):
                        convert = tuple(i for i in range(len(houses))
                                        if bits>>i&1 and i not in owned and house_born[i] < year)
                        for add in house_choices(4-len(houses) if plan.terminal else 0):
                            hs = [houses[i] for i in convert]+list(add)
                            if sum(HOUSE[h][1] for h in hs)<=cash-tax-30:
                                choices.append((sum(HOUSE[h][2] for h in hs),convert,add))
                    _,convert,add = max(choices,key=lambda x:x[0])
                    for i in convert:
                        owned.add(i)
                        potential += HOUSE[houses[i]][2]
                        book("租转买",-HOUSE[houses[i]][1])
                        actions.append(f"转买{houses[i]}位厂")
                    for h in add:
                        buy(h)
                assets = cash+sum(ar[t+1:])+10*sum(stock)+sum(b.value(year) for b in batches)
                assets += sum(HOUSE[houses[i]][1] for i in owned)
                assets += sum(n*(p+1)*10 for p,n in inventory.items())
                if not defaults and assets-debt-tax!=equity:
                    raise ArithmeticError(f"第{year}年末资产负债不平衡")
                annual.append(dict(年=year,动作=actions,市场=[m for m in plan.markets if progress[m]>=MARKETS[m]],
                                   ISO=mask,广告=ads,销量=sold-before_sales,现金=cash,权益=equity,
                                   潜力=potential,税=tax,原料预订=inbound[:]))
            if trace:
                history.append(dict(年=year,季=q,现金=cash,权益=equity,潜力=potential,
                                    应收=sum(ar[t+1:]),原料=stock[:],流水=events))
            if failure:
                break
        if failure:
            break
    return dict(score=0 if failure else round(equity*(100+potential)/100,2),
                cash=cash,equity=equity,potential=potential,low=low,low_at=low_at,sold=sold,
                defaults=defaults,failure=failure,repay_cash=repay_cash,history=history,annual=annual)
