"""季末保护回归测试。所有状态及平台请求均为本地替身。"""
import unittest
from unittest.mock import patch

import app


class QuarterGuardTest(unittest.TestCase):
    def setUp(self):
        self.state = {
            "company": {"cash": 650, "companyStatus": 1, "period": 0},
            "financial": {"salesAmount": 0}, "ops": ["djjs"],
            "workshop": [], "productLine": [], "transport": [], "loan": [],
        }
        self.rule = {
            "para": {"capital": 650, "administrativeExpenese": 10, "incomeTaxRate": 25},
            "material": [{"id": 1, "buyingPrice": 10}],
        }
        for key, value in (("_fetch_state", self.state), ("_get_rule", self.rule),
                           ("_load_retained", 0), ("_finish", {"ok": True})):
            self.enterContext(patch.object(app, key, return_value=value))
        self.post = self.enterContext(patch.object(app.sb, "post"))
        self.enterContext(patch.object(app.sb, "get", side_effect=AssertionError))

    def test_long_interest_rounded_once_per_year(self):
        self.state["loan"] = [{"loanType": 2, "loanValue": v} for v in (254, 224)]
        self.state["company"]["cash"] += 478
        self.assertEqual(app.api_end_quarter_costs()["requiredCash"], 10 + 478 + 48)

    def test_normal_and_preview(self):
        preview = app.op_end_quarter(dry_run=True)
        self.assertTrue(preview["estimate"]["safeToSubmit"])
        self.post.assert_not_called()
        self.assertTrue(app.op_end_quarter()["ok"])
        self.post.assert_called_once()

    def test_historical_bankruptcy(self):
        self.state["company"].update(period=3, cash=13)
        self.state["productLine"] = [{"configProductLine": {"maintenanceCost": v}}
                                     for v in (20, 20, 5, 5)]
        result = app.op_end_quarter()
        self.assertTrue(result["refused"])
        self.assertEqual(result["estimate"]["gap"], 47)
        self.post.assert_not_called()

    def test_reserve_without_double_counting_principal_or_tax(self):
        self.state.update(
            workshop=[{"workshopStatus": 2, "configWorkshop": {"rent": 20}}],
            transport=[{"productId": 1, "num": 4}],
            loan=[{"loanType": 1, "loanValue": 110}, {"loanType": 2, "loanValue": 100}],
            financial={"salesAmount": 42})
        self.state["company"]["cash"] = 902
        estimate = app.api_end_quarter_costs()
        self.assertTrue(estimate["safeToSubmit"])
        self.assertEqual(estimate["requiredCash"], 10 + 20 + 40 + 226 + 11)
        self.assertEqual(estimate["equityAfterReserve"], 650 + 42 - 11 - 10 - 20 - 16)

    def test_unconfirmed_costs_and_equity(self):
        self.state["company"]["period"] = 7
        self.state["productLine"] = [{"configProductLine": {"maintenanceCost": 5}}]
        self.assertTrue(app.op_end_quarter()["refused"])
        result = app.op_end_quarter(penalty_reserve=10, depreciation_reserve=626)
        self.assertEqual(result["estimate"]["equityAfterReserve"], -1)
        self.assertTrue(result["refused"])
        self.post.assert_not_called()
        self.assertTrue(app.op_end_quarter(penalty_reserve=10, depreciation_reserve=625)["ok"])

    def test_future_material_bill(self):
        self.state["transport"] = [{"productId": 1, "num": 65}]
        est = app.op_end_quarter()["estimate"]
        self.assertTrue(est["sufficient"])
        self.assertEqual(est["reserveGap"], 10)
        self.assertFalse(est["safeToSubmit"])
        self.post.assert_not_called()

    def test_missing_data_and_force(self):
        del self.state["loan"]
        self.assertTrue(app.op_end_quarter()["refused"])
        app.op_end_quarter(force=True, dry_run=True)
        self.post.assert_not_called()
        app.op_end_quarter(force=True)
        self.post.assert_called_once()

    def test_unbalanced_report(self):
        self.state["company"]["cash"] += 1
        self.assertTrue(app.op_end_quarter()["refused"])
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
