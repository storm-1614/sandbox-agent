"""经营经验检索、历史案例隔离与离线复算。"""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import memory

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("year,quarter,tags,expected", [
    (1, 1, ["厂房", "第一年"], "opening.md"),
    (2, 2, ["bom", "P5"], "parameters.md"),
    (3, 4, ["还本", "交货", "账期"], "opening.md"),
    (4, 1, ["订货会", "OVER"], "orders.md"),
    (5, 3, ["应收", "合并"], "finance.md"),
    (5, 4, ["报表", "抵亏"], "finance.md"),
    (6, 3, ["扩产", "提前交货"], "endgame.md"),
])
def test_strategy_by_context(year, quarter, tags, expected):
    result = memory.retrieve(year, quarter, "决策", tags)
    assert result["strategy"][0]["file"] == "docs/strategy/" + expected
    assert len(result["strategy"]) <= 3
    assert all(x["status"] == "active" for x in result["lessons"])
    assert expected in memory.render_retrieve_markdown(result)


def test_candidate_and_historical_events_are_separate():
    query = (5, 3, "交货", ["应收", "合并"])
    result = memory.retrieve(*query, include_candidates=True)
    assert result["lessons"][0]["id"] == "L000074"
    assert "527" in result["strategy"][0]["check"]
    with patch.object(memory, "load_episodes", return_value=[{"stage": "示例"}, {"stage": "历史资料整理"}]):
        assert not memory.retrieve(*query)["recent_episodes"]


def test_opcodes_do_not_match_partial_words_or_irrelevant_experience():
    result = memory.retrieve(2, 1, "决策", ["ddyl"], include_candidates=True)
    assert [item["topic"] for item in result["strategy"]] == ["物料与生产窗口"]
    assert result["lessons"][0]["id"] == "L000012"
    assert not memory.retrieve(2, 1, "决策", ["没有此专题"])["lessons"]


def test_strategy_files_and_source_ids():
    entries = json.loads((memory.STRATEGY_DIR / "index.json").read_text(encoding="utf-8"))
    for item in entries:
        assert (memory.STRATEGY_DIR / item["file"]).is_file()
    seeds = json.loads((ROOT / "memory/lessons.json").read_text(encoding="utf-8"))["lessons"]
    by_id = {item["id"]: item for item in seeds}
    assert len(by_id) == len(seeds)
    assert "计分资产" in by_id["L000016"]["title"]
    assert "自动线" in by_id["L000078"]["title"]
    for item in seeds:
        if item.get("source", "").startswith("历史经验 "):
            assert item["evidence"] and item["citations"]
            assert all((ROOT / path).is_file() for path in item["citations"])


def test_historical_market_lookup_keeps_empty_cells():
    result = memory.retrieve(5, 1, "广告", ["p3", "国内", "亚洲"])
    by_market = {r["市场"]: r for r in result["historical_markets"]}
    assert set(by_market) == {"国内", "亚洲"}
    assert by_market["国内"]["订单数"] == "0"
    assert by_market["亚洲"]["订单数"] == "21"
    assert "非本场预测" in memory.render_retrieve_markdown(result)
    assert not memory.retrieve(1, 1, tags=["P3"])["historical_markets"]
    assert not memory.retrieve(5, 1, tags=["P30"])["historical_markets"]


def test_historical_order_pool_reconciles_with_all_markets():
    import csv
    from collections import defaultdict
    from order_pool import _read_orders

    folder = memory.STRATEGY_DIR / "data"
    grouped = defaultdict(list)
    for key, order in _read_orders(folder / "orders.csv"):
        grouped[key].append(order)
    assert len(grouped) == 78 and sum(map(len, grouped.values())) == 1709
    with (folder / "markets.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    keys = set()
    for row in rows:
        key = int(row["年份"]), int(row["产品"][1:]), row["市场"]
        keys.add(key)
        orders = grouped.get(key, [])
        qty = sum(o.qty for o in orders)
        amount = sum(o.value for o in orders)
        assert int(row["订单数"]) == len(orders)
        assert int(row["件数"]) == qty and int(row["总金额"]) == amount
        assert abs(float(row["加权均价"]) - amount / (qty or 1)) <= 0.01
        assert int(row["双认证"]) == sum(o.iso == 3 for o in orders)
        assert int(row["现款单"]) == sum(o.lag == 0 for o in orders)
        assert int(row["按最晚交期当年收款单"]) == sum(o.lag + o.due <= 4 for o in orders)
    assert len(keys) == len(rows) == 125
    assert grouped.keys() <= keys


def test_anonymous_field_and_eligibility_totals():
    import csv

    folder = memory.STRATEGY_DIR / "data"
    with (folder / "field.csv").open(encoding="utf-8", newline="") as f:
        series = list(csv.DictReader(f))
    assert len(series) == 6
    for row in series:
        assert int(row["在营"]) + int(row["破产"]) == 30
        assert sum(int(row[k]) for k in ("第四年", "第五年", "第六年", "第七年")) == int(row["在营"])
    with (folder / "eligibility.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len({(r["年份"], r["市场"], r["产品"]) for r in rows}) == len(rows) == 75
    for r in rows:
        for iso in ("其中具备ISO9000", "其中具备ISO14000"):
            assert 0 <= int(r["其中双认证"]) <= int(r[iso]) <= int(r["产品市场已完成"]) <= int(r["同年首季在营"])
