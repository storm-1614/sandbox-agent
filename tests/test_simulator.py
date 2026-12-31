import unittest
import pytest
from simulator import Plan, Order, forecast, simulate, select
from optimize import candidates


class SimulationTests(unittest.TestCase):
    def test_market_data(self):
        self.assertTrue(all(price > 0 and demand >= n > 0
                            for price, demand, n in forecast().values()))
        self.assertNotIn((1, 2, "区域"), forecast())

    def test_deadlines_and_best_combination(self):
        offers = [Order("本地",3,300,2,0),Order("本地",3,120,4,0),
                  Order("本地",1,60,3,1),Order("本地",2,95,4,0)]
        self.assertEqual(select(offers,[0,0,3,3],20),offers[2:])
        self.assertEqual(select([Order("区域",1,20,4,0)],[0,0,3,3],20),[])

    def test_first_year(self):
        h = simulate(Plan(1),trace=True)["history"]
        self.assertEqual((h[3]["现金"],h[3]["权益"],h[3]["潜力"]),(475,535,30))
        self.assertEqual(h[3]["应收"],0)
        self.assertEqual(h[3]["原料"],[0]*4)

    def test_delivery_and_collection(self):
        h = simulate(Plan(),trace=True,scenario="无单",
                     actual={2:[Order("区域",2,140,4,4)]})["history"]
        self.assertEqual(h[4]["原料"],[0,1,1,0])
        self.assertEqual(h[5]["应收"],0)
        self.assertEqual(h[6]["应收"],140)
        self.assertIn(("应收回款",140,0),h[10]["流水"])

    def test_two_stage(self):
        r = simulate(Plan(4,"自动",1,loan=200,defensive=False),trace=True,
                     actual={2:[Order("区域",2,250,4,0)]})
        h = r["history"]
        self.assertIn(("P1开工1件",-10,0),h[4]["流水"])
        self.assertIn(("P4二次加工1件",-10,0),h[5]["流水"])
        self.assertIn(("区域交货2件 账期0季",250,150),h[7]["流水"])

    def test_invalid_plan(self):
        with self.assertRaises(ValueError):
            Plan(5,"自动",4)
        with self.assertRaises(ValueError):
            Plan(loan=2000)

    def test_no_orders(self):
        r = simulate(Plan(1,defensive=False),scenario="无单",trace=True)
        self.assertEqual(len(r["history"]),24)
        self.assertEqual(r["sold"],0)
        self.assertEqual(r["low"],229)
        self.assertEqual(r["score"],297.7)

    def test_failure_recorded(self):
        r = simulate(Plan(3,"柔性",6))
        self.assertTrue(r["failure"])
        self.assertEqual(r["score"],0)

    def test_deterministic(self):
        self.assertEqual(simulate(Plan(),123),simulate(Plan(),123))

    def test_balance_and_accounting(self):
        for plan in candidates():
            r = simulate(plan,87,trace=True)
            self.assertEqual(r["cash"],650+sum(a for h in r["history"] for _,a,_ in h["流水"]))
            self.assertEqual(r["equity"],650+sum(e for h in r["history"] for _,_,e in h["流水"]))


def test_tax_reset_and_rounding():
    from simulator import income_tax
    assert income_tax(40, -50, False) == (0, False)
    assert income_tax(60, -50, False) == (3, True)
    assert income_tax(60, 100, True) == (15, True)
    assert income_tax(-10, 100, True) == (0, False)
    assert income_tax(10, 90, False) == (25, True)


def test_expansion_and_terminal_assets(monkeypatch):
    # 各市场按配置顺序投放，令测试仅取决于下方自定义订单。
    monkeypatch.setattr("simulator.forecast", lambda: {})
    from simulator import MARKETS
    plan = Plan(1, "手工", 2, 11, tuple(MARKETS), 0, True, False,
                ((2,2,"自动",1),(3,3,"柔性",1),(4,2,"自动",1),(5,3,"自动",1)), True)
    # 人工构造充足资金以覆盖冲分分支，优化器不使用该夹具。
    actual = {y:{1:[Order("区域",2,760,4,0)],2:[Order("本地",2,760,4,0)],
                 3:[Order("国内",2,760,4,0)]} for y in range(2,7)}
    del actual[6][1]  # 末年不再生产 P1，腾出手工线位置。
    run = simulate(plan, trace=True, actual=actual)
    assert not run["failure"] and not run["defaults"]
    rows = run["annual"]
    assert rows[1]["ISO"] == 3 and rows[0]["ISO"] == 0
    assert "研发P2" in rows[1]["动作"] and "研发P3" in rows[2]["动作"]
    assert "冲分柔性×12" in rows[5]["动作"]
    assert "冲分自动×2" in rows[5]["动作"]
    assert "出售手工线×2" in rows[5]["动作"]
    assert run["potential"] == 350
    assert sum(v for name,_,v in run["history"][-1]["流水"] if name=="折旧")==-63
    assert run["score"] == round(run["equity"]*(100+run["potential"])/100,2)


def test_terminal_joint_best_and_zero_depreciation():
    from simulator import terminal_choice
    # 资金充足且仅剩1间空厂名额时：加租大厂比买大厂更能留钱批量建线，且新线当年0折旧。
    row,research,auto,flex = terminal_choice(900,0,1,1500,100,[])
    assert row[5] == (6,) and auto+flex > 0
    row2,research2,auto2,flex2 = terminal_choice(900,0,1,1500,100,[(1,20),(4,30)])
    assert row2[5] == (6,) and len(research2) >= 1
    plan = Plan(2,"自动",2,12,("本地","区域","国内","亚洲"),400,False,False,
                ((1,2,"手工",2),),True,3,house_size=4,loan_y4=400,short=((3,4,100),))
    run = simulate(plan,100000,"常规",trace=True)
    assert not run["failure"] and not run["defaults"]
    assert run["repay_cash"] is not None and run["repay_cash"] >= 30 and run["low"] >= 30
    year6 = run["annual"][5]["动作"]
    assert "还本400" in run["annual"][3]["动作"]
    assert any(a.startswith("冲分柔性×") or a.startswith("冲分自动×") for a in year6)
    # 第六年建成的线不加维护以外的折旧：只折旧先前年度建成的线。
    assert sum(v for name,_,v in run["history"][-1]["流水"] if name=="折旧") < 0


def test_loan_amounts_and_rounding():
    from loan_rules import loan_for_gap, loan_interest
    Plan(loan=135, loan_y3=204, loan_y4=604, short=((4,1,25),))
    Plan(loan=1950)
    for amount in (9, 35.2, True):
        with pytest.raises(ValueError):
            Plan(loan=amount)
        with pytest.raises(ValueError):
            Plan(short=((4,1,amount),))
    assert [loan_for_gap(n, 109) for n in (-1, 0, 1, 10, 39, 112)] == [0,0,10,10,39,109]
    assert loan_for_gap(30, 9) == 0
    assert loan_interest(135, long=True) == 14
    assert loan_interest(109) == 5


def test_simulated_credit_and_repayment_in_the_same_quarter_next_year():
    def flows(initial, quarter):
        result = simulate(Plan(loan=initial, loan_y3=224, short=((1,1,129),)), trace=True)
        return dict((name, amount) for name, amount, _ in result["history"][quarter]["流水"])
    assert flows(1841, 0)["短贷"] == 109
    assert flows(1841, 4)["短贷还本付息"] == -114
    assert "短贷" not in flows(1941, 0)
    assert flows(254, 12)["利息"] == -48


def test_invalid_short_and_offense_gate():
    with pytest.raises(ValueError):
        Plan(short=((4,1,9),))
    from optimize import passes_offense, offense_objective
    metrics = {name: dict(破产=0,违约=0,最低现金=30,还本后最低现金=30,平均成绩=100,下十分位=80)
               for name in ("常规","强竞争")}
    assert passes_offense(metrics)
    assert offense_objective(metrics) == 90
    metrics["强竞争"]["还本后最低现金"] = 29
    assert not passes_offense(metrics)


def test_simulation_result_replay():
    import json
    from dataclasses import asdict
    plan = Plan(short=((2, 1, 50),), expansion=((2, 1, "手工", 1),))
    restored = Plan(**json.loads(json.dumps(asdict(plan))))
    assert plan == restored
    assert simulate(plan, 42, trace=True) == simulate(restored, 42, trace=True)
