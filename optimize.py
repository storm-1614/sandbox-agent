"""离线筛选。标准输出为 JSON，不连接比赛平台。"""
import argparse
import json
from dataclasses import asdict, replace
from statistics import mean
from simulator import Plan, simulate, MARKETS, SCENARIOS, pool


def candidates():
    markets = tuple(MARKETS)
    yield Plan(1)
    for p in (1,2,3):
        for n in (2,3,4):
            for convert in (3,4,5,6):
                for ad in (11,31):
                    yield Plan(p,"手工",n,ad,markets[:3],0,True,False,
                               ((3,p,"自动",1),(5,p,"柔性",1)),True,convert_year=convert)
    for p in range(1,6):
        companion = {1:2,2:3,3:2,4:1,5:2}[p]
        growth = ((2,p,"自动",1),(3,companion,"自动",1),
                  (4,p,"柔性",1),(5,companion,"自动",2))
        for line in ("手工","自动","柔性"):
            if p>=4 and line=="手工":
                continue
            for n in range(1, (3 if p>=4 else 6)+1):
                # 对开局规模分层取样，包含三年长贷授信上限和非整十样本。
                for i,loan in enumerate((0,60,120,200,300,500,800,1200,1600,1940,1950,135,604)):
                    for width in range(2,6):
                        mask = (0,1,2,3)[(i+width+n)%4]
                        yield Plan(p,line,n,(10,11,30,31)[(i+width)%4],markets[:width],
                                   loan,False,False,growth,True,mask)
            # 对资金占用较低、全程无单仍可能存活的组合加密搜索。
            for n in (range(1,7) if line=="手工" else (1,2,3)):
                for width in (3,4,5):
                    for loan in (0,60,120,200):
                        for ad in (11,31):
                            for mask in (0,3):
                                yield Plan(p,line,n,ad,markets[:width],loan,False,False,
                                           growth,True,mask)
                                if width>=4 and n<=3:
                                    yield Plan(p,line,n,ad,markets,loan,False,False,
                                               ((2,p,"自动",1),(3,p,"自动",1),
                                                (4,p,"自动",1),(5,p,"柔性",1)),True,mask)


def evaluate(plan, seeds, scenario):
    seeds = tuple(seeds)
    runs = [simulate(plan, i, scenario) for i in seeds]
    scores = sorted(r["score"] for r in runs)
    repay = [r.get("repay_cash") for r in runs]
    repay_min = min(repay) if all(v is not None for v in repay) else -9999
    return dict(局数=len(runs), 破产=sum(bool(r["failure"]) for r in runs),
                违约=sum(r["defaults"] for r in runs), 最低现金=min(r["low"] for r in runs),
                还本后最低现金=repay_min,
                平均成绩=round(mean(scores), 2), 下十分位=scores[(len(scores)-1)//10],
                平均销量=round(mean(r["sold"] for r in runs), 2))


def offense_metrics(plan, seeds):
    return {"常规": evaluate(plan, seeds, "常规"), "强竞争": evaluate(plan, seeds, "强竞争")}


def passes_offense(metrics):
    for name in ("常规", "强竞争"):
        m = metrics[name]
        if m["破产"] or m["违约"] or m["最低现金"] < 30 or m["还本后最低现金"] < 30:
            return False
    return True


def offense_objective(metrics):
    """兼顾常规平均成绩与强竞争下十分位，抑制玻璃大炮。"""
    return round(0.5*(metrics["常规"]["平均成绩"] + metrics["强竞争"]["下十分位"]), 2)


def _opening_configs(p):
    q = 3 if p == 2 else 2
    configs = []
    # 首年租中厂/大厂 + 2/3/4/5 条自动线
    for groups in (2,3,4,5):
        for house in (4,6):
            if groups <= house:
                configs.append(("自动", groups, house, ()))
    # 首年自动线与手工/柔性混搭
    mixes = (
        (2, 1, "手工", 1), (2, 1, "柔性", 1),
        (2, 2, "手工", 2), (3, 1, "手工", 1),
        (3, 1, "柔性", 1), (4, 1, "手工", 1),
        (4, 1, "柔性", 1),
    )
    for base_groups, dummy, add_line, add_n in mixes:
        total = base_groups + add_n
        for house in (4,6):
            if total <= house:
                configs.append(("自动", base_groups, house,
                                ((1,p,add_line,add_n),)))
    # 纯柔性线开局对照，含五柔分季融资
    for groups in (2,3,4,5):
        for house in (4,6):
            if groups <= house:
                configs.append(("柔性", groups, house, ()))
    # 保留 0 分手工线旧路线作为对照（0 贷款档也参与同标准比较）
    for groups in (2,3,4,5):
        for house in (4,6):
            if groups <= house:
                configs.append(("手工", groups, house, ()))
    return configs


def _templates(p):
    q = 3 if p == 2 else 2
    return (
        (),
        ((2,p,"自动",1),(3,q,"自动",1),(4,p,"柔性",1),(5,q,"自动",2)),
        ((2,p,"自动",1),(3,q,"自动",1),(4,p,"自动",1),(5,q,"自动",1)),
        ((2,p,"自动",2),(3,q,"自动",1),(4,p,"自动",1),(5,q,"自动",1)),
        ((2,p,"柔性",1),(3,q,"自动",1),(4,p,"自动",1),(5,q,"自动",1)),
        ((2,p,"自动",1),(3,q,"自动",1),(4,4,"柔性",1),(5,5,"自动",1)),
        (((2,p,"自动",1),(3,q,"自动",1),(4,4,"自动",1),(5,5,"柔性",1)),
         ((3,4),(3,5))),
    )


def offensive_candidates():
    """争第一进攻档搜索空间：长贷 0/200/400/600/800 + 自动/柔性线 + P2/P3→P4/P5。"""
    markets_opts = (tuple(MARKETS)[:4], tuple(MARKETS))
    ads = (11,12,15,31)
    masks = (0,3)
    for loan in (0,200,400,600,800):
        for p in (2,3):
            for line,groups,house,opening_exp in _opening_configs(p):
                for ad in ads:
                    for markets in markets_opts:
                        for mask in masks:
                            for template in _templates(p):
                                if isinstance(template, tuple) and template and isinstance(template[0], tuple) and template and isinstance(template[0][0], tuple):
                                    expansion,research = template
                                else:
                                    expansion,research = template, ()
                                # 去重研发计划
                                research = tuple(dict.fromkeys(research))
                                # 长贷档默认在第4年续借同额，避免因到期还本后无周转资金被误杀；
                                # 复筛会同时试验不续借、半额续借与短贷过桥。
                                kwargs = dict(p=p, line=line, groups=groups, ad=ad,
                                              markets=markets, loan=loan, iso=False,
                                              defensive=False,
                                              expansion=opening_exp+expansion,
                                              terminal=True, iso_mask=mask,
                                              research=research, house_size=house)
                                if loan:
                                    kwargs["loan_y4"] = loan
                                yield Plan(**kwargs)
                                if line == "柔性" and groups == 5 and not loan:
                                    yield Plan(**kwargs, short=((1,3,300),(1,4,400),(2,1,250),
                                                               (2,3,160),(2,4,140)))


def financing_variants(plan):
    """对入围方案试验第3-4年续借、不续借与短贷过桥。"""
    base = replace(plan, loan_y4=0, short=()) if plan.loan else plan
    out = [base]
    if plan.loan:
        bridge = min(400, max(100, plan.loan//2))
        half_bridge = max(50, bridge//2)
        out.append(replace(base, loan_y4=plan.loan))
        out.append(replace(base, loan_y4=plan.loan//2 if plan.loan >= 400 else 0))
        out.append(replace(base, loan_y4=plan.loan, short=((3,4,bridge),)))
        out.append(replace(base, loan_y4=plan.loan, short=((3,4,half_bridge),)))
        out.append(replace(base, loan_y4=0, short=((3,4,bridge),)))
        out.append(replace(base, loan_y4=0, short=((4,1,bridge),)))
        out.append(replace(base, loan_y4=plan.loan, short=((4,1,bridge),)))
        out.append(replace(base, loan_y4=plan.loan, loan_y3=min(200,plan.loan)))
    return list(dict.fromkeys(out))


SECOND_SEEDS = tuple(range(20000,20050))
EXAMPLE_SEED = 100000
CATEGORIES = (("0W",(0,)), ("200W",(200,)), ("400W",(400,)), ("600W+",(600,800)))


def _cushion(metrics):
    return min(metrics["常规"]["最低现金"], metrics["强竞争"]["最低现金"],
               metrics["常规"]["还本后最低现金"], metrics["强竞争"]["还本后最低现金"])


def _quick_task(args):
    plan, seeds = args
    metrics = offense_metrics(plan, seeds)
    score = round(0.5*(metrics["常规"]["平均成绩"] + metrics["强竞争"]["下十分位"]), 2)
    return score, passes_offense(metrics), _cushion(metrics)


def _screen_task(args):
    plan, seeds = args
    return offense_metrics(plan, seeds)


def _validation_task(args):
    plan, seeds = args
    return offense_metrics(plan, seeds)


def _map_parallel(func, items, workers):
    if workers <= 1 or len(items) <= 8:
        return [func(x) for x in items]
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    ctx = multiprocessing.get_context()
    with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
        return list(ex.map(func, items, chunksize=max(1, len(items)//(workers*4))))


def comparison_table(result):
    rows = []
    for label, _loans in CATEGORIES:
        route = result["贷款档对比"][label]
        plan = route["方案"]
        v = route["验证"]
        reg, strong = v["常规"], v["强竞争"]
        annual = route["常规示例"]["annual"]
        rhythm = []
        for row in annual:
            acts = [a for a in row["动作"] if a not in ("长贷",) and not a.startswith("长贷")]
            year = row["年"]
            markets = len(row["市场"])
            iso = row["ISO"]
            rd = [a for a in acts if a.startswith("研发")]
            expansion = [a for a in acts if any(x in a for x in ("自动","柔性","手工","加租","买","租"))]
            ad = row["广告"]
            ad_txt = "/".join(f"P{p}:{min(a.values()) if a else 0}" for p,a in ad.items()) or "-"
            rhythm.append(f"Y{year}:{'+'.join(expansion) or '稳'};广告{ad_txt};市场{markets};ISO{iso}" + (f";{rd[0]}" if rd else ""))
        opening = (f"租{plan['house_size']}位厂 P{plan['p']} {plan['line']}×{plan['groups']}组 "
                   f"首年长贷{plan['loan']}W 广告{plan['ad']}W "
                   f"续借Y4={plan.get('loan_y4',0)} 短贷={plan.get('short',[])}")
        rows.append((label, opening, rhythm,
                     reg["平均成绩"], strong["平均成绩"], strong["下十分位"],
                     min(reg["还本后最低现金"], strong["还本后最低现金"]),
                     min(reg["最低现金"], strong["最低现金"]),
                     reg["破产"]+strong["破产"], reg["违约"]+strong["违约"],
                     route["常规示例"]["equity"], route["常规示例"]["potential"],
                     route["常规示例"]["score"]))
    lines = ["| 档位 | 开局配置 | 常规均分 | 强竞争均分 | 强竞争下十分位 | Y4还本后最低现金 | 全程最低现金 | 破产 | 违约 | Y6权益(示例) | 发展潜力(示例) | 终局总成绩(示例) |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        lines.append(f"| {r[0]} | {r[1]} | {r[3]} | {r[4]} | {r[5]} | {r[6]} | {r[7]} | {r[8]} | {r[9]} | {r[10]} | {r[11]} | {r[12]} |")
    lines.append("")
    lines.append("| 档位 | 各年扩产/研发/市场/ISO 节奏（种子100000常规示例） |")
    lines.append("|---|---|")
    for r in rows:
        lines.append(f"| {r[0]} | " + "；".join(r[2]) + " |")
    return "\n".join(lines)


def search(prefilter=4, screen=500, validate=500, workers=0, summary_only=False):
    workers = workers or min(16, __import__("os").cpu_count() or 1)
    prefilter_seeds = tuple(range(prefilter))
    screen_seeds = tuple(range(1000,1000+screen))
    validation_seeds = tuple(range(100000,100000+validate))
    base_plans = list(dict.fromkeys(offensive_candidates()))
    # 预筛同时评估“仅续借”与“续借+第3年Q4短贷过桥”，避免高贷档被到期还本直接淘汰。
    eval_plans = []
    for plan in base_plans:
        eval_plans.append(plan)
        if plan.loan:
            bridge = min(400, max(100, plan.loan//2))
            eval_plans.append(replace(plan, short=((3,4,bridge),)))
    eval_plans = list(dict.fromkeys(eval_plans))
    quick = _map_parallel(_quick_task, [(p, prefilter_seeds) for p in eval_plans], workers)
    trials = len(eval_plans) * prefilter * 2
    by_loan = {loan: [] for loan in (0,200,400,600,800)}
    for (score, ok, cushion), plan in zip(quick, eval_plans):
        if ok:
            by_loan[plan.loan].append((ok, score, cushion, plan))
    survivors = []
    seen = set()
    for loan, ranked in by_loan.items():
        ranked.sort(key=lambda x: (-x[1], repr(x[3])))
        if len(ranked) <= 600:
            chosen = ranked
        else:
            chosen = []
            chosen_seen = set()
            for floor in (60,50,40,30,0):
                bucket = [x for x in ranked if x[2] >= floor]
                count = 0
                for item in bucket:
                    if item[3] in chosen_seen:
                        continue
                    chosen_seen.add(item[3])
                    chosen.append(item)
                    count += 1
                    if count >= 120:
                        break
        for _, _, _, plan in chosen:
            if plan not in seen:
                seen.add(plan)
                survivors.append(plan)
    # 第二轮廉价预筛扩大到50局，剔除现金安全垫不足的玻璃大炮。
    second = _map_parallel(_screen_task, [(p, SECOND_SEEDS) for p in survivors], workers)
    trials += len(survivors) * len(SECOND_SEEDS) * 2
    stage2 = []
    for plan, metrics in zip(survivors, second):
        ok = passes_offense(metrics)
        stage2.append((ok, offense_objective(metrics), _cushion(metrics), plan, metrics))
    # 对二筛存活者再展开全部续借/短贷变体，补足不同过桥金额与时点。
    refined = []
    refined_seen = set()
    for label, loans in CATEGORIES:
        sub = [x for x in stage2 if x[3].loan in loans and x[0]]
        sub.sort(key=lambda x: (-x[1], repr(x[3])))
        for x in sub[:12]:
            for variant in financing_variants(x[3]):
                if variant not in refined_seen:
                    refined_seen.add(variant)
                    refined.append(variant)
    if refined:
        third = _map_parallel(_screen_task, [(p, SECOND_SEEDS) for p in refined], workers)
        trials += len(refined) * len(SECOND_SEEDS) * 2
        for plan, metrics in zip(refined, third):
            ok = passes_offense(metrics)
            stage2.append((ok, offense_objective(metrics), _cushion(metrics), plan, metrics))
    screen_pool = []
    screen_seen = set()
    for label, loans in CATEGORIES:
        sub = [x for x in stage2 if x[3].loan in loans and x[0]]
        sub.sort(key=lambda x: (-x[1], repr(x[3])))
        picked = sub[:20]
        if len(picked) < 20:
            extra = sorted([x for x in stage2 if x[3].loan in loans and not x[0]],
                           key=lambda x: (-x[1], repr(x[3])))
            picked.extend(extra[:20-len(picked)])
        for _, _, _, plan, _ in picked:
            if plan not in screen_seen:
                screen_seen.add(plan)
                screen_pool.append(plan)
    finalists = screen_pool
    screened = _map_parallel(_screen_task, [(p, screen_seeds) for p in finalists], workers)
    trials += len(finalists) * screen * 2
    passed = []
    for plan, metrics in zip(finalists, screened):
        if passes_offense(metrics):
            passed.append((offense_objective(metrics), plan, metrics))
    passed.sort(key=lambda x: (-x[0], repr(x[1])))
    winners = {}
    used_trials = 0
    for label, loans in CATEGORIES:
        chosen = None
        for obj, plan, screen_metrics in [x for x in passed if x[1].loan in loans][:8]:
            val_metrics = offense_metrics(plan, validation_seeds)
            used_trials += validate * 2
            if passes_offense(val_metrics):
                chosen = (plan, screen_metrics, val_metrics)
                break
        if chosen is None:
            raise RuntimeError(f"{label} 没有通过进攻档硬约束与独立验证的路线")
        plan, screen_metrics, val_metrics = chosen
        winners[label] = dict(方案=asdict(plan), 初筛=screen_metrics,
                              初筛综合目标=offense_objective(screen_metrics),
                              验证=val_metrics, 验证综合目标=offense_objective(val_metrics),
                              常规示例=simulate(plan, EXAMPLE_SEED))
    # 稳健保底档对照：全情景 0 破产 0 违约的老标准。
    def robust_report(plan):
        metrics = {}
        for s in SCENARIOS:
            seeds = range(1 if s == "无单" else validate)
            m = evaluate(plan, [100000+i for i in seeds], s)
            if m["破产"] or m["违约"]:
                return None
            metrics[s] = m
        return dict(方案=asdict(plan), 验证=metrics,
                    常规示例=simulate(plan, EXAMPLE_SEED))
    safe = robust_report(Plan(1))
    trials += validate*4 + 1 + used_trials
    routes = list(winners.values())
    ranked_routes = sorted(routes, key=lambda r: -r["验证综合目标"])
    return dict(
        排序="进攻档硬约束：常规与强竞争均0破产0违约、全程最低现金≥30W、第4年Q1长贷还本后现金≥30W；目标=0.5*(常规均分+强竞争下十分位)。稳健保底档仍按全情景0破产0违约对照。",
        示例种子=EXAMPLE_SEED, 订单数=sum(map(len, pool().values())),
        候选数=len(base_plans), 预筛评估数=len(eval_plans), 复筛候选数=len(survivors),
        进五百局初筛数=len(finalists), 筛选局数=trials, 通过初筛=len(passed),
        预筛种子数=prefilter, 二筛种子数=len(SECOND_SEEDS), 训练种子数=screen,
        独立验证种子数=validate, 稳健候选=safe,
        贷款档对比=winners, 进攻前三=ranked_routes[:3],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefilter", type=int, default=4,
                        help="廉价预筛种子数（不计入进攻档初筛500局）")
    parser.add_argument("--screen", type=int, default=500,
                        help="进攻档初筛种子数，按要求每路线至少500局")
    parser.add_argument("--validate", type=int, default=500,
                        help="独立验证种子数，按要求每路线至少500局")
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--trace", type=int, help="输出指定档位指定种子的常规逐季流水")
    parser.add_argument("--table", action="store_true", help="额外输出同屏对比表")
    parser.add_argument("--out", help="将完整 JSON 写入文件")
    args = parser.parse_args()
    if not 0 < args.prefilter <= 100000 or args.screen < 500 or args.validate < 500:
        parser.error("预筛次数应为正；进攻档初筛与独立验证每路线均至少500局")
    result = search(args.prefilter, args.screen, args.validate, args.workers)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    else:
        print(text)
    if args.trace is not None:
        for label in ("0W","200W","400W","600W+"):
            plan = Plan(**result["贷款档对比"][label]["方案"])
            result.setdefault("示例流水", {})[label] = simulate(plan, args.trace, trace=True)["history"]
        print(json.dumps(result["示例流水"], ensure_ascii=False, indent=2), file=__import__("sys").stderr)
    if args.table:
        print(comparison_table(result), file=__import__("sys").stderr)
