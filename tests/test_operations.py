"""操作 API 的本地 Mock 回归测试，不访问平台。"""
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

import app


class LoanOperationTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(app, "ALLOW_SHORT_LOANS", True).start()
        patch.object(app, "LOAN_RECEIPTS", Path(self.tmp.name)).start()
        self.get = patch.object(app.sb, "get", side_effect=self.page).start()
        self.post = patch.object(app.sb, "submit_loan_once", side_effect=self.submit).start()
        self.state = patch.object(app, "_fetch_state", return_value={
            "company": {"period": 0, "companyStatus": 1, "cash": 38,
                        "id": 1, "matchId": 2, "userId": 3},
            "ops": ["cd","dd"], "loan": []}).start()

    @staticmethod
    def page(path):
        lt = 1 if "shortLoan" in path else 2
        return httpx.Response(200,text=f'<input id="loanType" value="{lt}">'
                              '<input id="maxLoan" value="240"><input id="maxYear" value="3">')

    def submit(self, page, data):
        import copy
        after = copy.deepcopy(self.state.return_value)
        lt = data["loanType"]
        after["company"]["cash"] += data["loanAmounts"]
        after["loan"].append({"loanType":lt,"loanValue":data["loanAmounts"],
                              "loanRemainder":4 if lt == 1 else data["loanYear"]})
        after["ops"].remove("dd" if lt == 1 else "cd")
        self.state.return_value = after
        return httpx.Response(200,json={"result":"true"})

    def test_q4_real_form_error_page_and_no_second_post(self):
        from unittest.mock import Mock
        self.state.return_value["company"].update(period=11, cash=269)
        self.state.return_value["loan"] = [{"loanType":2,"loanValue":400,"loanRemainder":1}]
        self.get.side_effect = lambda _: httpx.Response(200, text=
            '<input id="loanType" value="1"><input id="maxLoan" value="1112">')
        handler = Mock(return_value=httpx.Response(200, text="<html>系统发生错误</html>"))
        self.post.side_effect = app.SandboxClient.submit_loan_once.__get__(app.sb)
        with httpx.Client(base_url="https://example.invalid", transport=httpx.MockTransport(handler)) as client, \
                patch.object(app.sb, "client", client), patch.object(app.sb, "logged_in", True), \
                patch.object(app, "_load_retained", return_value=-146):
            check = app.api_loan_check(350)
            self.assertEqual((check["credit"], check["interest"], check["repayAtMaturity"]), (1112,18,368))
            handler.assert_not_called()
            out = app.op_loan(app.LoanIn(amount=350))
            self.assertEqual((out["posting"], out["cashDelta"], out["addedLoans"]), ("not_observed",0,[]))
            self.assertEqual(out["responseKind"], "系统错误页")
            with self.assertRaises(HTTPException):
                app.op_loan(app.LoanIn(amount=349))
        handler.assert_called_once()
        req = handler.call_args.args[0]
        self.assertEqual((req.method, req.url.path), ("POST", "/sandbox/operation/loan/applyForLoanAjax.jhtml"))
        self.assertEqual(req.content, b"loanAmounts=350&loanYear=1&loanType=1")
        self.assertEqual(req.headers["origin"], app.TARGET)
        self.assertEqual(req.headers["referer"], app.TARGET + "/sandbox/operation/loan/shortLoan.jhtml")
        self.assertEqual(req.headers["x-requested-with"], "XMLHttpRequest")
        self.assertTrue(req.headers["content-type"].startswith("application/x-www-form-urlencoded"))

    def test_loan_boundaries_and_no_rounding(self):
        self.assertEqual(app.api_loan_check(10)["repayAtMaturity"], 11)
        for value in (True, 10.1, "10"):
            with self.assertRaises(ValueError):
                app.LoanIn(amount=value)
        self.state.return_value["ops"] = ["tfgg"]
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=109))
        self.post.assert_not_called()

    def test_malformed_principal_never_confirms(self):
        def malformed(page, data):
            response = self.submit(page, data)
            self.state.return_value["loan"][0]["loanValue"] = 20.5
            return response
        self.post.side_effect = malformed
        self.assertEqual(app.op_loan(app.LoanIn(amount=20))["posting"], "unverified")

    def test_generic_request_cannot_submit_or_retry_loan(self):
        with patch.object(app.sb, "ensure_login") as login, patch.object(app.sb, "_send") as send:
            with self.assertRaises(HTTPException) as error:
                app.sb.request("POST", app.LOAN_SUBMIT + "?v=1")
            self.assertEqual(error.exception.status_code, 409)
            login.assert_not_called()
            send.assert_not_called()

    def test_expired_session_stops_without_retry(self):
        self.post.side_effect = None
        self.post.return_value = httpx.Response(200, text="登录失效")
        out = app.op_loan(app.LoanIn(amount=39))
        self.assertEqual((out["responseKind"], out["posting"]), ("登录失效", "not_observed"))
        self.post.assert_called_once()

    def test_q2_error_page_and_duplicate(self):
        self.post.side_effect = None
        self.post.return_value = httpx.Response(200,text="<html>系统发生错误</html>")
        out = app.op_loan(app.LoanIn(amount=20))
        self.assertEqual(out["posting"],"not_observed")
        self.assertEqual(out["responseKind"],"系统错误页")
        self.assertFalse(out["ok"])
        self.assertFalse(app.api_loan_check(20)["ok"])
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=30))
        self.post.assert_called_once()

    def test_missing_window_and_mismatched_page(self):
        self.state.return_value["ops"] = ["ddyl"]
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=20))
        self.get.assert_not_called()
        self.state.return_value["ops"] = ["dd"]
        self.get.side_effect = lambda _: self.page("longLoan")
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=20))
        self.post.assert_not_called()

    def test_check_is_read_only(self):
        out = app.api_loan_check(20)
        self.assertTrue(out["ok"])
        self.assertFalse(out["submitted"])
        self.post.assert_not_called()
        self.assertEqual(list(app.LOAN_RECEIPTS.iterdir()), [])

    def test_success_without_cash_is_not_success(self):
        self.post.side_effect = None
        self.post.return_value = httpx.Response(200,json={"result":"true"})
        self.assertFalse(app.op_loan(app.LoanIn(amount=20))["ok"])

    def test_timeout_after_posting(self):
        def timeout(page, data):
            self.submit(page, data)
            raise httpx.ReadTimeout("timeout")
        self.post.side_effect = timeout
        out = app.op_loan(app.LoanIn(amount=20))
        self.assertTrue(out["ok"])
        self.assertEqual(out["posting"],"confirmed")
        self.assertEqual(out["exceptionType"],"ReadTimeout")
        self.post.assert_called_once()

    def test_unreadable_state_after_write(self):
        self.state.side_effect = [self.state.return_value, httpx.ReadTimeout("timeout")]
        out = app.op_loan(app.LoanIn(amount=20))
        self.assertEqual(out["posting"],"unverified")
        self.assertFalse(out["ok"])
        self.post.assert_called_once()

    def test_partial_result_never_confirmed(self):
        def partial(page, data):
            r = self.submit(page,data)
            self.state.return_value["loan"][0]["loanRemainder"] = 2
            return r
        self.post.side_effect = partial
        self.assertEqual(app.op_loan(app.LoanIn(amount=20))["posting"], "unverified")

    def test_no_replay_on_redirect_or_expired_session(self):
        for response in (httpx.Response(307,headers={"Location": "/repeat"}),
                         httpx.Response(200,text="登录失效")):
            with self.subTest(response=response):
                from unittest.mock import Mock
                handler = Mock(return_value=response)
                with httpx.Client(base_url="https://example.invalid",
                                  transport=httpx.MockTransport(handler),
                                  follow_redirects=True) as client:
                    with patch.object(app.sb,"client",client), patch.object(app.sb,"logged_in",True):
                        app.SandboxClient.submit_loan_once(app.sb,"/shortLoan",{"loanAmounts":20})
                handler.assert_called_once()
                self.assertEqual(handler.call_args.args[0].url.path,app.LOAN_SUBMIT)

    def test_combined_principal_and_prior_year_limit(self):
        self.state.return_value["company"]["period"] = 4
        self.state.return_value["loan"] = [
            {"loanType": 1, "loanValue": 910, "loanRemainder": 1},
            {"loanType": 2, "loanValue": 480, "loanRemainder": 2}]
        with patch.object(app, "_load_retained", return_value=-120):
            with self.assertRaises(HTTPException):
                app.op_loan(app.LoanIn(amount=220, years=3, loan_type="long"))
            self.post.assert_not_called()
            app.op_loan(app.LoanIn(amount=200, years=3, loan_type="long"))
            self.post.assert_called_once()

    def test_missing_loan_list_refused(self):
        del self.state.return_value["loan"]
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=20))
        self.post.assert_not_called()

    def test_long_loan_uses_verified_form_fields(self):
        out = app.op_loan(app.LoanIn(amount=135, years=3, loan_type="long"))
        self.assertTrue(out["ok"])
        self.get.assert_called_once_with("/sandbox/operation/loan/longLoan.jhtml")
        self.post.assert_called_once_with(
            "/sandbox/operation/loan/longLoan.jhtml",
            {"loanAmounts": 135, "loanYear": 3, "loanType": 2},
        )

    def test_short_loan_is_one_year_and_accepts_109(self):
        out = app.op_loan(app.LoanIn(amount=109, loan_type="short"))
        self.assertTrue(out["ok"])
        self.get.assert_called_once_with("/sandbox/operation/loan/shortLoan.jhtml")
        self.post.assert_called_once_with(
            "/sandbox/operation/loan/shortLoan.jhtml",
            {"loanAmounts": 109, "loanYear": 1, "loanType": 1},
        )

    def test_invalid_amount_or_term_is_rejected_before_network(self):
        for body in (
            app.LoanIn(amount=0, loan_type="short"),
            app.LoanIn(amount=9, loan_type="short"),
            app.LoanIn(amount=10, years=2, loan_type="short"),
            app.LoanIn(amount=9, years=2, loan_type="long"),
            app.LoanIn(amount=200, years=4, loan_type="long"),
        ):
            with self.subTest(body=body), self.assertRaises(HTTPException):
                app.op_loan(body)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_platform_quota_is_checked_before_submit(self):
        with self.assertRaises(HTTPException) as ctx:
            app.op_loan(app.LoanIn(amount=260, years=1, loan_type="long"))
        self.assertEqual(ctx.exception.status_code, 400)
        self.get.assert_called_once_with("/sandbox/operation/loan/longLoan.jhtml")
        self.post.assert_not_called()

    def test_missing_quota_fails_closed(self):
        self.get.side_effect = None
        self.get.return_value = httpx.Response(200, text="<form></form>")
        with self.assertRaises(HTTPException) as ctx:
            app.op_loan(app.LoanIn(amount=20, years=1, loan_type="long"))
        self.assertEqual(ctx.exception.status_code, 502)
        self.post.assert_not_called()

    def test_non_200_and_malformed_quota_fail_closed(self):
        for response in (
            httpx.Response(503, text='<input id="maxLoan" value="240">'),
            httpx.Response(
                200,
                text='<input id="maxLoan" value="240.5"><input id="maxYear" value="3">',
            ),
            httpx.Response(
                200,
                text='<input id="maxLoan" value="240"><input id="maxYear" value="2">',
            ),
        ):
            self.get.side_effect = None
            self.get.return_value = response
            with self.assertRaises(HTTPException):
                app.op_loan(app.LoanIn(amount=200, years=3, loan_type="long"))
            self.post.assert_not_called()

    def test_unsupported_numeric_loan_type_is_rejected(self):
        with self.assertRaises(HTTPException):
            app.op_loan(app.LoanIn(amount=20, years=1, loan_type=3))
        self.get.assert_not_called()
        self.post.assert_not_called()


class OtherOperationPayloadTests(unittest.TestCase):
    def setUp(self):
        self.post = patch.object(app.sb, "post").start()
        patch.object(app, "_finish", return_value={"ok": True}).start()
        self.addCleanup(patch.stopall)

    def test_buy_workshop_payload(self):
        with patch.object(app, "_workshop_type_id", return_value=7):
            app.op_buy_workshop(app.BuyWorkshopIn(workshop="中厂房", buy_type="buy"))
        self.post.assert_called_once_with(
            "/sandbox/operation/workshop/buyWorkshopAjax.jhtml",
            data={"workshopId": 7, "buyType": 1},
        )

    def test_change_product_line_payload(self):
        with patch.object(app, "_product_id", return_value=4):
            app.op_change_product_line(app.ChangeProductLineIn(line_ids=[7, 9], product=4))
        self.post.assert_called_once_with(
            "/sandbox/operation/productLine/submitChangeAjax.jhtml",
            data={"productLineIds": "7,9,", "productId": 4},
        )

    def test_sell_material_payload(self):
        with patch.object(app, "_material_id", return_value=2):
            app.op_emergency_sell_material(app.QuantitiesIn(quantities={"R2": 3}))
        self.post.assert_called_once_with(
            "/sandbox/operation/sell/submitSellMaterialAjax.jhtml",
            data={"ids": "2,", "nums": "3,"},
        )

    def test_discount_workshop_uses_id(self):
        app.op_discount_workshop(app.DiscountWorkshopIn(workshop_id=45))
        self.post.assert_called_once_with(
            "/sandbox/operation/workshop/submitDiscountAjax.jhtml", data={"id": 45}
        )


class ReadOnlyStateTests(unittest.TestCase):
    def test_user_info_state_uses_get(self):
        payload = {"result": "true", "body": {"company": {"id": 8, "year": 2}}}
        with patch.object(app.sb, "get", return_value=httpx.Response(200, json=payload)) as get, \
             patch.object(app.sb, "post") as post:
            state = app._fetch_state()
        self.assertEqual(state["company"], {"id": 8, "year": 2})
        get.assert_called_once_with("/sandbox/student/userInfo.jhtml")
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def test_workshop_modes_and_sale_payload():
    with patch.object(app.sb, "post") as post, patch.object(app, "_finish"):
        for alias, mode in [("买转租",0), ("buy_to_rent",0), ("退租",1), ("租转买",2)]:
            app.op_dispose_workshop(app.DisposeWorkshopIn(workshop_id=9, dispose_type=alias))
            post.assert_called_once_with("/sandbox/operation/workshop/submitDisposeWorkshopAjax.jhtml",
                                         data={"workshopId":9, "disposeType":mode})
            post.reset_mock()
        app.op_sell_product_line(app.LineIdsIn(line_ids=[5, 6]))
        post.assert_called_once_with("/sandbox/operation/productLine/submitSellProductLineAjax.jhtml",
                                     data={"ids":"5,6,"})


def test_development_payloads():
    cases = [
        (app.op_develop_product, app.DevelopProductIn(products=[1]), "_product_id",
         "production/submitDevelopProductAjax.jhtml", "productIds"),
        (app.op_develop_market, app.DevelopMarketIn(markets=[1]), "_market_id",
         "market/submitDevelopMarketAjax.jhtml", "ids"),
        (app.op_develop_iso, app.DevelopIsoIn(isos=[1]), "_iso_id",
         "iso/submitDevelopIsoAjax.jhtml", "ids"),
    ]
    for op, body, resolver, path, field in cases:
        with patch.object(app.sb, "post") as post, patch.object(app, "_finish"), \
             patch.object(app, resolver, return_value=1):
            op(body)
            post.assert_called_once_with("/sandbox/operation/"+path, data={field:"1,"})
