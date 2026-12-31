"""订货会选单与手工报表台账的本地单元测试（全部使用替身，不访问平台）。"""
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

import app


class OrderFairLiveTests(unittest.TestCase):
    def sample(self, current_user=101):
        return {
            "1": {
                "status": 1,
                "product": 1,
                "time": 56,
                "user": current_user,
                "users": [
                    {"userId": 101, "ad": 10, "totalAd": 10, "sale": 0, "chances": 1, "abandon": False},
                    {"userId": 102, "ad": 30, "totalAd": 30, "sale": 0, "chances": 2, "abandon": False},
                ],
                "orders": [
                    {"id": 901, "orderNo": "DEMO-04", "marketId": 1, "productId": 1,
                     "amount": 183, "deliveryPeriod": 4, "iso": 0, "num": 3, "receivablePeriod": 1},
                ],
            }
        }

    def test_parse_our_turn(self):
        out = app._parse_order_fair_live(
            self.sample(101),
            our_user_id=101,
            rule={"market": [{"id": 1, "name": "本地"}], "product": [{"id": 1, "name": "P1"}]},
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out["our_turn"], ["1"])
        self.assertEqual(out["our_turn_markets"], ["本地"])
        m = out["markets"]["1"]
        self.assertEqual(m["market"], "本地")
        self.assertEqual(m["product"], "P1")
        self.assertEqual(m["seconds_left"], 56)
        self.assertTrue(m["is_our_turn"])
        self.assertEqual(out["our"]["1"]["chances"], 1)
        self.assertEqual(len(m["orders"]), 1)

    def test_parse_other_turn(self):
        out = app._parse_order_fair_live(
            self.sample(102), our_user_id=101,
            rule={"market": [{"id": 1, "name": "本地"}], "product": [{"id": 1, "name": "P1"}]},
        )
        self.assertEqual(out["our_turn"], [])
        self.assertFalse(out["markets"]["1"]["is_our_turn"])
        self.assertEqual(out["markets"]["1"]["current_user_id"], 102)

    def test_parse_over_and_invalid(self):
        self.assertTrue(app._parse_order_fair_live("over")["over"])
        self.assertFalse(app._parse_order_fair_live("not-json")["ok"])

    def test_live_endpoint(self):
        payload = {"result": "true", "body": json.dumps(self.sample(101))}
        with patch.object(app.sb, "post", side_effect=AssertionError), patch.object(app.sb, "get", return_value=httpx.Response(200, json=payload)) as get, \
             patch.object(app, "_fetch_state", return_value={"company": {"userId": 101}}), \
             patch.object(app, "_get_rule", return_value={
                 "market": [{"id": 1, "name": "本地"}], "product": [{"id": 1, "name": "P1"}]}):
            out = app.op_order_fair_live()
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], "/sandbox/operation/orderFair/getOrderFairInfoAjax.jhtml")
        self.assertTrue(out["ok"])
        self.assertEqual(out["our_turn"], ["1"])

    def test_select_order_endpoint(self):
        with patch.object(app.sb, "post", return_value=httpx.Response(200, json={"result": "true"})) as post, \
             patch.object(app, "_finish", return_value={"ok": True}) as finish:
            out = app.op_select_order(app.SelectOrderIn(order_id=901))
        self.assertTrue(out["ok"])
        post.assert_called_once_with(
            "/sandbox/operation/orderFair/selectOrderAjax.jhtml", data={"orderId": 901}
        )
        finish.assert_called_once()

    def test_abandon_order_endpoint(self):
        with patch.object(app, "_market_id", return_value=1) as mid, \
             patch.object(app.sb, "post", return_value=httpx.Response(200, json={"result": "true"})) as post, \
             patch.object(app, "_finish", return_value={"ok": True}):
            app.op_abandon_order(app.AbandonOrderIn(market="本地"))
        mid.assert_called_once_with("本地")
        post.assert_called_once_with(
            "/sandbox/operation/orderFair/abandonOrderAjax.jhtml", data={"marketId": 1}
        )
        with self.assertRaises(HTTPException):
            app.op_abandon_order(app.AbandonOrderIn())

    def test_ajax_endpoint_discovery(self):
        html = '<script>url: "/sandbox/operation/orderFair/selectOrderAjax.jhtml"</script>'
        self.assertEqual(app._ajax_endpoints(html), ["/sandbox/operation/orderFair/selectOrderAjax.jhtml"])


class ManualReportLedgerTests(unittest.TestCase):
    def test_extract_net_profit(self):
        for fields in (
            {"profit": {"anualNetProfit": -115}},
            {"profit.annualNetProfit": "-115"},
            {"annualNetProfit": -115},
        ):
            self.assertEqual(app._extract_net_profit(fields), -115)
        self.assertIsNone(app._extract_net_profit({"other": 1}))

    def test_manual_submit_records_ledger(self):
        state = {"company": {"year": 1, "period": 7, "matchId": 7, "userId": 101}}
        with patch.object(app, "_fetch_state", return_value=state), \
             patch.object(app.sb, "post", return_value=httpx.Response(200, json={"result": "true"})), \
             patch.object(app, "_finish", return_value={"ok": True}), \
             patch.object(app, "_add_retained") as add:
            out = app.op_submit_report(app.ReportIn(fields={"profit": {"anualNetProfit": -115}}))
        self.assertTrue(out["ok"])
        add.assert_called_once_with(state, -115, 1)

    def test_failed_submit_does_not_record(self):
        with patch.object(app, "_fetch_state", return_value={"company": {"year": 1}}), \
             patch.object(app.sb, "post", return_value=httpx.Response(200, json={"result": "false"})), \
             patch.object(app, "_finish", return_value={"ok": False}), \
             patch.object(app, "_add_retained") as add:
            out = app.op_submit_report(app.ReportIn(fields={"profit": {"anualNetProfit": -115}}))
        self.assertFalse(out["ok"])
        add.assert_not_called()


if __name__ == "__main__":
    unittest.main()
