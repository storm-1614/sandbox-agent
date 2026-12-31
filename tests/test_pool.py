import unittest

import pytest

from order_pool import Order, _chances, forecast, pick, pool, select


class OrderPoolTests(unittest.TestCase):
    def test_demo_pool_and_forecast(self):
        key = (2, 1, "本地")
        orders = pool()[key]
        self.assertEqual(len(orders), 24)
        self.assertEqual({o.iso for o in orders}, {0})
        qty = sum(o.qty for o in orders)
        self.assertEqual(forecast()[key], (sum(o.value for o in orders) / qty, qty, 24))

    def test_iso_mask_and_unique_rows(self):
        orders = pool()[3, 4, "国内"]
        self.assertEqual({o.iso for o in orders}, {0, 1, 2, 3})
        rows = [o.row for orders in pool().values() for o in orders]
        self.assertEqual(len(set(rows)), len(rows))

    def test_select_is_capacity_and_deadline_aware(self):
        orders = [Order("本地", 3, 300, 2, 0), Order("本地", 3, 120, 4, 0),
                  Order("本地", 1, 60, 3, 1), Order("本地", 2, 95, 4, 0)]
        self.assertEqual(select(orders, [0, 0, 3, 3], 20), orders[2:])

    def test_actual_orders_still_obey_ads_iso_and_capacity(self):
        actual = [Order("本地", 1, 80, 3, 0, 0),
                  Order("本地", 1, 90, 4, 0, 1),
                  Order("区域", 1, 100, 4, 0, 0)]
        out = pick(2, 1, {"本地": 10}, 0, 3, "无单", [0, 0, 1, 1], 20, actual=actual)
        self.assertEqual(out, [actual[0]])
        out = pick(2, 1, {"本地": 30}, 1, 3, "无单", [0, 0, 2, 2], 20, actual=actual)
        self.assertEqual(out, [actual[0], actual[1]])

    def test_chances_continue_past_three_and_actual_picks_best(self):
        self.assertEqual([_chances(x) for x in (9, 10, 29, 30, 50, 90, 110)],
                         [0, 1, 1, 2, 3, 5, 6])
        actual = [Order("本地", 1, 40, 4, 0), Order("本地", 1, 100, 4, 0),
                  Order("本地", 1, 70, 4, 0)]
        out = pick(2, 1, {"本地": 30}, 0, 7, "强竞争", [0, 0, 3, 3], 20,
                   actual=actual)
        self.assertEqual(out, [actual[1], actual[2]])

    def test_competition_is_deterministic_and_strong_mode_changes_queue(self):
        args = (2, 1, {"本地": 50}, 0, 19)
        normal = pick(*args, "常规", [20] * 4, 1, totals={"本地": 60})
        again = pick(*args, "常规", [20] * 4, 1, totals={"本地": 60})
        strong = pick(*args, "强竞争", [20] * 4, 1, totals={"本地": 60})
        self.assertEqual(normal, again)
        self.assertNotEqual(normal, strong)

    def test_scenario_and_ad_thresholds(self):
        self.assertEqual(pick(2, 1, {"本地": 9}, 0, 1, "常规", [9] * 4, 1), [])
        self.assertEqual(pick(2, 1, {"本地": 10}, 0, 1, "无单", [99] * 4, 1), [])
        self.assertEqual(pick(2, 1, {"本地": 10}, 0, 1, "次年无单", [99] * 4, 1), [])


@pytest.fixture
def custom_orders(tmp_path, monkeypatch):
    path = tmp_path / "orders.csv"
    monkeypatch.setenv("SANDBOX_ORDERS_CSV", str(path))
    pool.cache_clear()
    forecast.cache_clear()
    yield path
    pool.cache_clear()
    forecast.cache_clear()


HEADER = "年份,产品,市场,数量,总价,交货期,账期,ISO\n"


def test_custom_orders(custom_orders):
    custom_orders.write_text(HEADER + "2,P1,本地,2,80,3,0,无\n2,P1,本地,1,70,2,4,ISO9\n",
                             encoding="utf-8-sig")
    assert forecast() == {(2, 1, "本地"): (50, 3, 2)}
    assert pool()[2, 1, "本地"][1] == Order("本地", 1, 70, 2, 4, 1, 3)


@pytest.mark.parametrize("csv_text", [
    "", HEADER, HEADER + "2,P1,本地,2,80,5,0,无", HEADER + "3,P6,本地,2,80,3,0,无",
    HEADER + "2,P1,本地,1,80,2,0", HEADER + "2,P1,本地,1,80,3,0,未知",
])
def test_invalid_orders(custom_orders, csv_text):
    custom_orders.write_text(csv_text, encoding="utf-8")
    with pytest.raises(ValueError):
        pool()


if __name__ == "__main__":
    unittest.main()
