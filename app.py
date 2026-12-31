"""创业沙盘（大学生创业模拟平台）学生端网页操作 API。

把平台学生端操作封装为 REST 接口，供自动化脚本或对话式 Agent 调用。
只支持学生账号；不包含教师端 / 管理端接口。

运行:
    uvicorn app:app --host 0.0.0.0 --port 8000
接口文档:
    http://127.0.0.1:8000/docs
账号配置:
    配置文件 config.json（默认读取项目根目录，可用 SANDBOX_CONFIG 指定路径）
              {"url": "...", "username": "...", "password": "..."}
    环境变量（可选，优先级高于配置文件）:
              SANDBOX_URL / SANDBOX_USER / SANDBOX_PASS
"""
from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
import os
import pathlib
import re
import threading
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, StrictInt

from loan_rules import loan_interest, valid_principal

BASE_DIR = pathlib.Path(__file__).resolve().parent
CONFIG_PATH = pathlib.Path(os.environ.get("SANDBOX_CONFIG", BASE_DIR / "config.json"))
INITIAL_EQUITY = 650


def _load_config() -> dict[str, Any]:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"读取配置文件失败 {CONFIG_PATH}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"配置文件格式错误 {CONFIG_PATH}: 顶层必须是 JSON 对象")
    return data


_CONFIG = _load_config()


def _setting(env_name: str, config_key: str, default: str) -> str:
    """环境变量优先，其次 config.json，最后内置默认值。"""
    value = os.environ.get(env_name)
    if value:
        return value
    value = _CONFIG.get(config_key)
    if value is not None and str(value):
        return str(value)
    return default


TARGET = _setting("SANDBOX_URL", "url", "http://127.0.0.1:8080").rstrip("/")
SANDBOX = TARGET + "/sandbox"

app = FastAPI(
    title="创业沙盘网页操作 API",
    description=(
        "大学生创业模拟平台学生端全套操作接口：登录、状态、贷款、原料、厂房、生产线、"
        "生产、研发、市场/ISO、订单、广告、报表、贴现、应急采购/出售、情报、通知、规则/预测。"
    ),
    version="2.2.0",
)


# --------------------------------------------------------------------------- #
# 沙盘会话客户端（自动登录、失效重登、Cookie 持久化）
# --------------------------------------------------------------------------- #
class SandboxClient:
    def __init__(self) -> None:
        self.username = _setting("SANDBOX_USER", "username", "")
        self.password = _setting("SANDBOX_PASS", "password", "")
        self.client = httpx.Client(base_url=TARGET, timeout=30.0, follow_redirects=True)
        self.logged_in = False
        self._lock = threading.RLock()

    def login(self, username: str | None = None, password: str | None = None) -> dict[str, Any]:
        if username:
            self.username = username
        if password:
            self.password = password
        if not self.username or not self.password:
            raise HTTPException(
                401,
                detail=f"未配置账号密码：请在 {CONFIG_PATH} 中填写 username/password，"
                       "或设置环境变量 SANDBOX_USER / SANDBOX_PASS",
            )
        with self._lock:
            self.client.get("/sandbox/login/login.jhtml")
            r = self.client.post(
                "/sandbox/login/submitLoginAjax.jhtml",
                data={"name": self.username, "password": self.password},
            )
            try:
                j = r.json()
            except Exception:
                j = None
            ok = bool(j and str(j.get("result")) == "true")
            self.logged_in = ok
            if not ok:
                msg = (j or {}).get("body") if isinstance(j, dict) else r.text[:200]
                raise HTTPException(401, detail=f"登录失败: {msg}")
            return {"ok": True, "username": self.username, "redirect": j.get("body")}

    def ensure_login(self) -> None:
        if not self.logged_in:
            self.login()

    STUDENT_ONLY_PREFIXES = (
        "/sandbox/teacher/", "/sandbox/manager/", "/sandbox/privilege/",
        "/sandbox/user/", "/sandbox/data/", "/sandbox/rule/", "/sandbox/match/",
    )

    def _send(
        self,
        method: str,
        path: str,
        params: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if not path.startswith("/"):
            path = "/" + path
        route = path.split("?", 1)[0]
        if route.startswith(self.STUDENT_ONLY_PREFIXES):
            raise HTTPException(403, detail="本客户端仅支持学生端接口，已拒绝教师端/管理端路径")
        with self._lock:
            return self.client.request(method, path, params=params, data=data, headers=headers)

    def request(
        self,
        method: str,
        path: str,
        params: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
        retry: bool = True,
    ) -> httpx.Response:
        # 通用请求会在登录失效时重发，禁止经此路径申请贷款。
        if httpx.URL(path).path.rstrip("/").endswith("/applyForLoanAjax.jhtml"):
            raise HTTPException(409, "申请贷款须使用 /api/ops/loan 单次提交并核账")
        self.ensure_login()
        r = self._send(method, path, params=params, data=data, headers=headers)
        if retry and ("登录失效" in r.text or "请重新" in r.text and "login.jhtml" in r.text):
            self.login()
            r = self._send(method, path, params=params, data=data, headers=headers)
        return r

    def submit_loan_once(self, page: str, data: dict[str, int]) -> httpx.Response:
        # 不走 request 的失效重登重发分支，307/308 也不能重放借款。
        with self._lock:
            self.ensure_login()
            return self.client.post(
                LOAN_SUBMIT, data=data, follow_redirects=False,
                headers={"X-Requested-With": "XMLHttpRequest", "Origin": TARGET,
                         "Referer": TARGET + page,
                         "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            )

    def post(self, path: str, data: dict[str, Any] | None = None) -> httpx.Response:
        return self.request("POST", path, data=data or {})

    def get(self, path: str, params: Any = None) -> httpx.Response:
        return self.request("GET", path, params=params)


sb = SandboxClient()


# --------------------------------------------------------------------------- #
# 通用解析工具
# --------------------------------------------------------------------------- #
def _normalize(r: httpx.Response) -> dict[str, Any]:
    """把平台响应规整为 {ok, result, message, body} 或非 JSON 错误描述。"""
    text = r.text.strip()
    try:
        j = json.loads(text)
    except Exception:
        snippet = text[:1500]
        return {
            "ok": False,
            "http_status": r.status_code,
            "platform_error": True,
            "error": "平台返回了非 JSON 响应（通常是 500 错误页）",
            "text": snippet,
        }
    if not isinstance(j, dict) or "result" not in j:
        return {"ok": False, "http_status": r.status_code, "body": j, "raw": text[:1000]}
    body = j.get("body")
    parsed_body: Any = body
    if isinstance(body, str):
        try:
            parsed_body = json.loads(body)
        except Exception:
            parsed_body = body
    return {
        "ok": str(j.get("result")) == "true",
        "http_status": r.status_code,
        "result": j.get("result"),
        "message": body if isinstance(body, str) else parsed_body,
        "body": parsed_body,
    }


def _eval_json(html: str, var: str) -> Any:
    m = re.search(r"var\s+" + re.escape(var) + r"\s*=\s*eval\((.*?)\)\s*;", html, re.S)
    if not m:
        m = re.search(r"var\s+" + re.escape(var) + r"\s*=\s*eval\((.*?)\)", html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1).strip())
    except Exception:
        return None


def _page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style"]):
        t.decompose()
    lines = [" ".join(x.split()) for x in soup.get_text("\n").splitlines()]
    return "\n".join(x for x in lines if x)


def _ajax_endpoints(html: str) -> list[str]:
    """从页面内联 JS 中提取 /sandbox/...jhtml 端点，便于发现尚未封装的提交地址。"""
    return sorted(set(re.findall(r'["\'](/sandbox/[^"\']+?\.jhtml)["\']', html or "")))


def _kv(prefix: str, values: list[Any]) -> str:
    """平台多数接口要求逗号分隔且带尾逗号，如 "10,10,4,4," / "38555,38556,"。"""
    return ",".join(str(v) for v in values) + ("," if values else "")


_rule_cache: dict[str, Any] = {"data": None, "ts": 0.0}
_cache_lock = threading.Lock()


def _get_rule(use_cache: bool = True) -> dict[str, Any]:
    with _cache_lock:
        if use_cache and _rule_cache["data"] is not None and time.time() - _rule_cache["ts"] < 30:
            return _rule_cache["data"]
    r = sb.get("/sandbox/common/rule.jhtml")
    data = _eval_json(r.text, "rule")
    if not isinstance(data, dict):
        raise HTTPException(502, detail="解析规则页失败")
    with _cache_lock:
        _rule_cache["data"] = data
        _rule_cache["ts"] = time.time()
    return data


def _resolve(items: list[dict[str, Any]], value: Any, label: str, aliases: dict[str, int] | None = None) -> int:
    if isinstance(value, bool):
        raise HTTPException(400, detail=f"{label} 取值无效: {value!r}")
    if isinstance(value, int):
        return value
    s = str(value).strip()
    if s.isdigit():
        return int(s)
    for it in items:
        if str(it.get("name", "")) == s or str(it.get("name", "")).lower() == s.lower():
            return int(it["id"])
    if aliases:
        for k, v in aliases.items():
            if k.lower() == s.lower():
                return v
    names = [it.get("name") for it in items]
    raise HTTPException(400, detail=f"未知的{label}: {value!r}，可选: {names}")


def _material_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["material"], v, "原料", {"R1": 1, "R2": 2, "R3": 3, "R4": 4})


def _product_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["product"], v, "产品", {f"P{i}": i for i in range(1, 6)})


def _line_type_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["productLine"], v, "生产线类型")


def _workshop_type_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["workshop"], v, "厂房类型")


def _market_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["market"], v, "市场")


def _iso_id(v: Any) -> int:
    rule = _get_rule()
    return _resolve(rule["iso"], v, "ISO")


def _fetch_state() -> dict[str, Any]:
    # 当前平台该接口支持 GET；状态读取不需要发送 POST。
    r = sb.get("/sandbox/student/userInfo.jhtml")
    n = _normalize(r)
    if not n.get("ok"):
        raise HTTPException(502, detail=f"读取用户状态失败: {n.get('message') or n.get('error')}")
    return n["body"]


def _state_summary(state: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        d = state or _fetch_state()
    except Exception:
        return {}
    c = d.get("company", {})
    return {
        "company": c.get("name"),
        "period": c.get("periodString"),
        "periodIndex": c.get("period"),
        "year": c.get("year"),
        "mainStep": c.get("mainStep"),
        "cash": c.get("cash"),
        "status": c.get("statusString"),
        "companyStatus": c.get("companyStatus"),
        "ops": d.get("ops", []),
    }


def _finish(r: httpx.Response, with_state: bool = True) -> dict[str, Any]:
    out = _normalize(r)
    if with_state:
        out["state"] = _state_summary()
    return out


def _bool_to_int(v: Any, mapping: dict[str, int], label: str) -> int:
    if isinstance(v, int):
        return v
    s = str(v).strip().lower()
    if s.isdigit():
        return int(s)
    if s in mapping:
        return mapping[s]
    raise HTTPException(400, detail=f"未知的{label}: {v!r}，可选: {sorted(mapping)}")


# --------------------------------------------------------------------------- #
# 常量映射与目录
# --------------------------------------------------------------------------- #
def _bool_setting(env_name: str, config_key: str, default: bool = True) -> bool:
    value = os.environ.get(env_name)
    if value is None:
        value = _CONFIG.get(config_key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


# 短贷是否允许通过 API 提交；可用环境变量 SANDBOX_ALLOW_SHORT_LOANS=0 或
# config.json 的 allow_short_loans=false 关闭。单次提交 + 回读核账语义不变。
ALLOW_SHORT_LOANS = _bool_setting("SANDBOX_ALLOW_SHORT_LOANS", "allow_short_loans", True)


OPS_META: dict[str, dict[str, str]] = {
    "dhh": {"name": "参加订货会", "api": "GET /api/ops/order-fair-live / POST /api/ops/select-order / POST /api/ops/abandon-order", "page": "/sandbox/operation/orderFair/index.jhtml"},
    "jph": {"name": "参加竞拍会", "api": "GET /api/ops/auction-fair", "page": "/sandbox/operation/auctionFair/index.jhtml"},
    "cd": {"name": "申请长贷", "api": "POST /api/ops/loan (loan_type=long)", "page": "/sandbox/operation/loan/longLoan.jhtml"},
    "djks": {"name": "当季开始", "api": "POST /api/ops/start-quarter", "page": "/sandbox/operation/quarter/startPage.jhtml"},
    "dd": {"name": "申请短贷", "api": "POST /api/ops/loan (loan_type=short)", "page": "/sandbox/operation/loan/shortLoan.jhtml"},
    "gxyl": {"name": "更新原料库", "api": "POST /api/ops/update-material", "page": "/sandbox/operation/material/updateMaterial.jhtml"},
    "ddyl": {"name": "订购原料", "api": "POST /api/ops/buy-material", "page": "/sandbox/operation/material/buyMaterial.jhtml"},
    "gzcf": {"name": "购(租)厂房", "api": "POST /api/ops/buy-workshop", "page": "/sandbox/operation/workshop/index.jhtml"},
    "xjscx": {"name": "新建生产线", "api": "POST /api/ops/new-product-line", "page": "/sandbox/operation/productLine/newProductLine.jhtml"},
    "zjscx": {"name": "在建生产线", "api": "POST /api/ops/invest-product-line", "page": "/sandbox/operation/productLine/buildingProductLine.jhtml"},
    "scxzc": {"name": "生产线转产", "api": "POST /api/ops/change-product-line", "page": "/sandbox/operation/productLine/productLineChange.jhtml"},
    "jxzc": {"name": "继续转产", "api": "POST /api/ops/continue-change-product-line", "page": "/sandbox/operation/productLine/productLineChanging.jhtml"},
    "csscx": {"name": "出售生产线", "api": "POST /api/ops/sell-product-line", "page": "/sandbox/operation/productLine/productLineSell.jhtml"},
    "kssc": {"name": "开始生产", "api": "POST /api/ops/start-production", "page": "/sandbox/operation/production/startProduce.jhtml"},
    "gxysk": {"name": "更新应收账款", "api": "POST /api/ops/update-receivable", "page": "/sandbox/operation/receivable/getReceivable.jhtml"},
    "jh": {"name": "按订单交货", "api": "POST /api/ops/deliver", "page": "/sandbox/operation/order/delivery.jhtml"},
    "cfcl": {"name": "厂房处理", "api": "POST /api/ops/dispose-workshop", "page": "/sandbox/operation/workshop/disposeWorkshop.jhtml"},
    "cpyf": {"name": "产品研发", "api": "POST /api/ops/develop-product", "page": "/sandbox/operation/production/developingProduct.jhtml"},
    "ktsc": {"name": "市场开拓", "api": "POST /api/ops/develop-market", "page": "/sandbox/operation/market/developingMarket.jhtml"},
    "isotz": {"name": "ISO投资", "api": "POST /api/ops/develop-iso", "page": "/sandbox/operation/iso/developingIso.jhtml"},
    "djjs": {"name": "当季结束", "api": "POST /api/ops/end-quarter", "page": "/sandbox/operation/quarter/endQuarter.jhtml"},
    "txbb": {"name": "填写报表", "api": "POST /api/ops/submit-report", "page": "/sandbox/operation/report/index.jhtml"},
    "tfgg": {"name": "投放广告", "api": "POST /api/ops/advertise", "page": "/sandbox/operation/ad/advertising.jhtml"},
}

ALWAYS_OPS = [
    {"name": "贴现(应收款)", "api": "POST /api/ops/receivable-discount", "page": "/sandbox/operation/discount/receivableDiscount.jhtml"},
    {"name": "紧急采购", "api": "POST /api/ops/emergency-buy-{material,product}", "page": "/sandbox/operation/purchase/emergency.jhtml"},
    {"name": "出售库存", "api": "POST /api/ops/emergency-sell-{material,product}", "page": "/sandbox/operation/sell/emergency.jhtml"},
    {"name": "厂房贴现", "api": "POST /api/ops/discount-workshop", "page": "/sandbox/operation/workshop/discount.jhtml"},
    {"name": "订单信息", "api": "GET /api/ops/orders", "page": "/sandbox/operation/order/list.jhtml"},
    {"name": "间谍", "api": "GET /api/ops/spy-users / POST /api/ops/spy", "page": "/sandbox/operation/spy/index.jhtml"},
    {"name": "公告/师生消息", "api": "GET /api/notices / POST /api/notices/send", "page": "/sandbox/student/notice/index.jhtml"},
]

CATALOG = [
    {"method": "GET", "endpoint": "/api/health", "desc": "目标站与登录状态检查"},
    {"method": "POST", "endpoint": "/api/login", "desc": "登录/切换账号 {username,password}"},
    {"method": "GET", "endpoint": "/api/state", "desc": "完整状态（公司/财务/原料/产品/生产线/厂房/贷款/应收/研发/运输/可操作项）"},
    {"method": "GET", "endpoint": "/api/analysis/end-quarter-costs", "desc": "预估季末应付款（管理费+年末维护费）与现金是否足够"},
    {"method": "POST", "endpoint": "/api/ops/end-quarter?dry_run=true", "desc": "当季结束：默认现金不足会拒绝；dry_run 只预估；force=true 强制执行"},
    {"method": "GET", "endpoint": "/api/ops", "desc": "当前可操作项及对应 API 映射"},
    {"method": "GET", "endpoint": "/api/catalog", "desc": "全部操作目录与平台端点对照"},
    {"method": "GET", "endpoint": "/api/rule", "desc": "规则数据（产品/原料/市场/ISO/生产线/厂房/参数/BOM）"},
    {"method": "GET", "endpoint": "/api/meta", "desc": "名称↔ID 映射与固定选项"},
    {"method": "GET", "endpoint": "/api/market-forecast", "desc": "市场预测（均价/需求量/订单张数）"},
    {"method": "GET", "endpoint": "/api/students", "desc": "同场学生/公司列表（来自首页 mapUsers）"},
    {"method": "GET", "endpoint": "/api/guide?num=1..4", "desc": "新手指南文本"},
    {"method": "GET", "endpoint": "/api/page?path=/sandbox/...", "desc": "获取原始页面 HTML（自动登录/重登）"},
    {"method": "POST", "endpoint": "/api/raw", "desc": "通用原始请求 {path,method,params,data}"},
    {"method": "POST", "endpoint": "/api/ops/start-quarter", "desc": "当季开始（djks）"},
    {"method": "POST", "endpoint": "/api/ops/end-quarter", "desc": "当季结束（djjs）"},
    {"method": "GET", "endpoint": "/api/analysis/loan-check", "desc": "贷款只读预检，短贷含利息及到期本息"},
    {"method": "POST", "endpoint": "/api/ops/loan", "desc": "申请贷款 {amount,years,loan_type:short|long}"},
    {"method": "POST", "endpoint": "/api/ops/update-material", "desc": "更新原料库（gxyl）"},
    {"method": "POST", "endpoint": "/api/ops/buy-material", "desc": "订购原料（ddyl）{quantities:{R1:n,...}}"},
    {"method": "POST", "endpoint": "/api/ops/buy-workshop", "desc": "购/租厂房（gzcf）{workshop,buy_type:buy|rent}"},
    {"method": "POST", "endpoint": "/api/ops/dispose-workshop", "desc": "厂房处理（cfcl）{workshop_id,dispose_type:sell|rent_out|rent_to_buy}"},
    {"method": "POST", "endpoint": "/api/ops/discount-workshop", "desc": "厂房贴现 {workshop_id}"},
    {"method": "POST", "endpoint": "/api/ops/new-product-line", "desc": "新建生产线（xjscx）{workshop_id,line_type,product}"},
    {"method": "POST", "endpoint": "/api/ops/invest-product-line", "desc": "在建生产线（zjscx）{line_ids}"},
    {"method": "POST", "endpoint": "/api/ops/change-product-line", "desc": "生产线转产（scxzc）{line_ids,product}"},
    {"method": "POST", "endpoint": "/api/ops/continue-change-product-line", "desc": "继续转产（jxzc）{line_ids}"},
    {"method": "POST", "endpoint": "/api/ops/sell-product-line", "desc": "出售生产线（csscx）{line_ids}"},
    {"method": "POST", "endpoint": "/api/ops/start-production", "desc": "开始生产（kssc）{line_ids}"},
    {"method": "POST", "endpoint": "/api/ops/develop-product", "desc": "产品研发（cpyf）{products:[P1,P4]}"},
    {"method": "POST", "endpoint": "/api/ops/develop-market", "desc": "市场开拓（ktsc，Q4）{markets:[本地,区域]}"},
    {"method": "POST", "endpoint": "/api/ops/develop-iso", "desc": "ISO投资（isotz，Q4）{isos:[ISO9000]}"},
    {"method": "POST", "endpoint": "/api/ops/update-receivable", "desc": "更新应收账款（gxysk）"},
    {"method": "POST", "endpoint": "/api/ops/deliver", "desc": "按订单交货（jh）{order_id}"},
    {"method": "POST", "endpoint": "/api/ops/advertise", "desc": "投放广告（tfgg）{ads:[{market,product,adCost}]}"},
    {"method": "POST", "endpoint": "/api/ops/emergency-buy-material", "desc": "紧急采购原料 {quantities}"},
    {"method": "POST", "endpoint": "/api/ops/emergency-buy-product", "desc": "紧急采购产品 {quantities}"},
    {"method": "POST", "endpoint": "/api/ops/emergency-sell-material", "desc": "出售原料 {quantities}"},
    {"method": "POST", "endpoint": "/api/ops/emergency-sell-product", "desc": "出售产品 {quantities}"},
    {"method": "POST", "endpoint": "/api/ops/receivable-discount", "desc": "应收款贴现 {q1,q2,q3,q4}"},
    {"method": "GET", "endpoint": "/api/ops/orders", "desc": "订单列表（order/list.jhtml 解析）"},
    {"method": "GET", "endpoint": "/api/ops/deliverable-orders", "desc": "可交货订单（order/delivery.jhtml 解析）"},
    {"method": "GET", "endpoint": "/api/ops/spy-users", "desc": "间谍可选学生列表"},
    {"method": "POST", "endpoint": "/api/ops/spy", "desc": "获取情报 {user_id}"},
    {"method": "GET", "endpoint": "/api/ops/order-fair", "desc": "订货会页面状态与内联 AJAX 端点（dhh）"},
    {"method": "GET", "endpoint": "/api/ops/order-fair-live", "desc": "订货会实时选单状态（市场/产品/当前用户/倒计时/订单/我方是否轮到）"},
    {"method": "POST", "endpoint": "/api/ops/select-order", "desc": "在当前轮次选择订单 {order_id}"},
    {"method": "POST", "endpoint": "/api/ops/abandon-order", "desc": "放弃某市场的剩余选单机会 {market} 或 {market_id}"},
    {"method": "GET", "endpoint": "/api/ops/auction-fair", "desc": "竞拍会页面状态与内联 AJAX 端点（jph）"},
    {"method": "GET", "endpoint": "/api/ops/report-form", "desc": "报表字段与暂存数据"},
    {"method": "GET", "endpoint": "/api/analysis/report-preview", "desc": "三张报表自动测算（综合费用表/利润表/资产负债表，含平衡校验）"},
    {"method": "GET", "endpoint": "/api/analysis/balance-sheet", "desc": "资产负债表自动测算（资产/负债/权益及合计）"},
    {"method": "GET", "endpoint": "/api/analysis/report-ledger", "desc": "读取本地利润留存台账 report_ledger.json"},
    {"method": "POST", "endpoint": "/api/ops/submit-report", "desc": "提交报表 {fields:{...}}"},
    {"method": "POST", "endpoint": "/api/ops/submit-report-auto", "desc": "自动测算并提交三张报表（支持 dry_run/cache_only）"},
    {"method": "POST", "endpoint": "/api/ops/cache-report", "desc": "暂存报表 {fields:{...}}"},
    {"method": "GET", "endpoint": "/api/ops/report-cache", "desc": "读取报表暂存"},
    {"method": "GET", "endpoint": "/api/notices", "desc": "公告/消息列表"},
    {"method": "GET", "endpoint": "/api/notices/state", "desc": "是否有新通知（getNoticeState）"},
    {"method": "GET", "endpoint": "/api/notices/download?notice_id=", "desc": "通知附件下载页（downloadFileIndex）"},
    {"method": "POST", "endpoint": "/api/notices/send", "desc": "发送消息给教师 {content}"},
    {"method": "GET", "endpoint": "/api/register", "desc": "注册/首次登录页面（register.jhtml）"},
    {"method": "POST", "endpoint": "/api/logout", "desc": "退出登录（logout.jhtml）"},
    {"method": "GET", "endpoint": "/api/ops/workshop-dispose-options", "desc": "厂房处理选项页"},
]


# --------------------------------------------------------------------------- #
# 请求模型
# --------------------------------------------------------------------------- #
class LoginIn(BaseModel):
    username: str | None = None
    password: str | None = None


class RawIn(BaseModel):
    path: str
    method: str = "GET"
    params: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class LoanIn(BaseModel):
    amount: StrictInt
    years: StrictInt = 1
    loan_type: str | StrictInt = "short"


class BuyMaterialIn(BaseModel):
    quantities: dict[str, int]


class BuyWorkshopIn(BaseModel):
    workshop: str | int
    buy_type: str | int


class DisposeWorkshopIn(BaseModel):
    workshop_id: int
    dispose_type: str | int = 0


class DiscountWorkshopIn(BaseModel):
    workshop_id: int


class NewProductLineIn(BaseModel):
    workshop_id: int
    line_type: str | int
    product: str | int


class LineIdsIn(BaseModel):
    line_ids: list[int]


class ChangeProductLineIn(BaseModel):
    line_ids: list[int]
    product: str | int


class DevelopProductIn(BaseModel):
    products: list[str | int]


class DevelopMarketIn(BaseModel):
    markets: list[str | int]


class DevelopIsoIn(BaseModel):
    isos: list[str | int]


class DeliverIn(BaseModel):
    order_id: int


class SelectOrderIn(BaseModel):
    order_id: int


class AbandonOrderIn(BaseModel):
    market: str | int | None = None
    market_id: int | None = None


class AdvertiseIn(BaseModel):
    ads: list[dict[str, Any]]


class QuantitiesIn(BaseModel):
    quantities: dict[str, int]


class ReceivableDiscountIn(BaseModel):
    q1: int = 0
    q2: int = 0
    q3: int = 0
    q4: int = 0


class ReportIn(BaseModel):
    fields: dict[str, Any]


class SpyIn(BaseModel):
    user_id: int


class NoticeSendIn(BaseModel):
    content: str


# --------------------------------------------------------------------------- #
# 首页
# --------------------------------------------------------------------------- #
INDEX_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><title>创业沙盘网页操作 API</title>
<style>
body{font-family:system-ui,sans-serif;margin:24px;max-width:1150px}
h1{font-size:22px} code{background:#f2f2f2;padding:1px 4px;border-radius:3px}
.row{display:flex;gap:24px;flex-wrap:wrap}
.card{border:1px solid #ddd;border-radius:8px;padding:16px;flex:1;min-width:320px}
pre{background:#111;color:#eee;padding:12px;border-radius:6px;overflow:auto;max-height:460px}
table{border-collapse:collapse;font-size:13px;width:100%}
td,th{border-bottom:1px solid #eee;padding:5px 6px;text-align:left;vertical-align:top}
</style></head><body>
<h1>大学生创业模拟平台 · 网页操作 API</h1>
<p>目标: <code>__TARGET__/sandbox</code> · <a href="/docs">Swagger 文档</a> · <a href="/openapi.json">OpenAPI</a> · <a href="/api/state">当前状态</a></p>
<div class="row">
 <div class="card"><h3>当前状态（/api/state 摘要）</h3><pre id="state">加载中...</pre></div>
 <div class="card"><h3>操作目录（/api/catalog）</h3><table id="catalog"><thead><tr><th>方法</th><th>端点</th><th>说明</th></tr></thead><tbody></tbody></table></div>
</div>
<script>
fetch('/api/state').then(r=>r.json()).then(d=>{
  const c=d.company||{};
  document.getElementById('state').textContent=JSON.stringify({
    company:c.name, period:c.periodString, cash:c.cash, status:c.statusString,
    mainStep:c.mainStep, ops:d.ops, opsDetail:d.ops_detail,
    material:d.material, product:d.product, productLine:d.productLine,
    workshop:d.workshop
  },null,2);
}).catch(e=>document.getElementById('state').textContent=String(e));
fetch('/api/catalog').then(r=>r.json()).then(d=>{
  const tb=document.querySelector('#catalog tbody');
  for(const c of d.operations){
    const tr=document.createElement('tr');
    tr.innerHTML='<td><code>'+c.method+'</code></td><td><code>'+c.endpoint+'</code></td><td>'+c.desc+'</td>';
    tb.appendChild(tr);
  }
});
</script></body></html>
"""


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index() -> str:
    return INDEX_HTML.replace("__TARGET__", TARGET)


# --------------------------------------------------------------------------- #
# 元信息 / 认证
# --------------------------------------------------------------------------- #
@app.get("/api/health", tags=["meta"], summary="健康检查")
def api_health() -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        r = httpx.get(TARGET + "/sandbox/login/login.jhtml", timeout=10.0, follow_redirects=True)
        return {
            "ok": r.status_code == 200,
            "target": TARGET,
            "sandbox": SANDBOX,
            "http_status": r.status_code,
            "logged_in": sb.logged_in,
            "username": sb.username,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "target": TARGET, "error": f"{type(e).__name__}: {e}"}


@app.post("/api/login", tags=["meta"], summary="登录/切换账号")
def api_login(body: LoginIn) -> dict[str, Any]:
    return sb.login(body.username, body.password)


@app.get("/api/state", tags=["state"], summary="完整用户状态")
def api_state() -> dict[str, Any]:
    d = _fetch_state()
    ops = d.get("ops", [])
    d["ops_detail"] = {code: OPS_META.get(code, {"name": code}) for code in ops}
    return d


@app.get("/api/ops", tags=["state"], summary="当前可操作项")
def api_current_ops() -> dict[str, Any]:
    d = _fetch_state()
    c = d.get("company", {})
    return {
        "period": c.get("periodString"),
        "mainStep": c.get("mainStep"),
        "status": c.get("statusString"),
        "ops": d.get("ops", []),
        "ops_detail": {code: OPS_META.get(code, {"name": code}) for code in d.get("ops", [])},
        "always": ALWAYS_OPS,
    }


@app.get("/api/catalog", tags=["meta"], summary="全部操作目录")
def api_catalog() -> dict[str, Any]:
    return {
        "target": SANDBOX,
        "ops": OPS_META,
        "always": ALWAYS_OPS,
        "operations": CATALOG,
        "hints": {
            "ids": "平台 id：原料1-4，产品1-5，市场1-5，ISO 1-2，厂房2141/2142/2143，线型4136/4137/4138/4139；API 均支持传名称或 id",
            "list_format": "line_ids/products/markets/isos 可直接传 JSON 数组，API 内部转成平台要求的逗号尾格式",
            "cash_warning": "当季结束会扣管理费/研发/市场/ISO/租金等，现金不足会触发破产，操作前先确认现金",
            "loan_note": "申请前先读 /api/analysis/loan-check；以现金和借据双重回读确认，异常禁止自动重发",
            "order_fair_note": (
                "订货会实时状态用 GET /api/ops/order-fair-live，选单用 POST /api/ops/select-order，"
                "放弃用 POST /api/ops/abandon-order；竞拍会提交端点仍待发现，"
                "可查看 /api/ops/auction-fair 返回的 ajax_endpoints。"
            ),
        },
    }


@app.get("/api/rule", tags=["meta"], summary="规则数据")
def api_rule() -> dict[str, Any]:
    return _get_rule(use_cache=False)


@app.get("/api/meta", tags=["meta"], summary="名称↔ID 映射与固定选项")
def api_meta() -> dict[str, Any]:
    rule = _get_rule()
    return {
        "productLine": {it["name"]: it["id"] for it in rule.get("productLine", [])},
        "workshop": {it["name"]: it["id"] for it in rule.get("workshop", [])},
        "product": {it["name"]: it["id"] for it in rule.get("product", [])},
        "material": {it["name"]: it["id"] for it in rule.get("material", [])},
        "market": {it["name"]: it["id"] for it in rule.get("market", [])},
        "iso": {it["name"]: it["id"] for it in rule.get("iso", [])},
        "loan_type": {"short": 1, "long": 2},
        "buy_type": {"buy": 1, "rent": 2},
        "dispose_type": {"sell": 0, "buy_to_rent": 0, "rent_out": 1, "rent_to_buy": 2},
        "bool_map": {"short": 1, "long": 2, "buy": 1, "rent": 2, "sell": 0, "buy_to_rent": 0, "rent_out": 1, "rent_to_buy": 2},
        "rule": rule,
    }


@app.get("/api/market-forecast", tags=["meta"], summary="市场预测")
def api_market_forecast() -> dict[str, Any]:
    r = sb.get("/sandbox/common/marketForecast.jhtml")
    lst = _eval_json(r.text, "list")
    products = _eval_json(r.text, "products") or _get_rule().get("product", [])
    markets = _eval_json(r.text, "markets") or _get_rule().get("market", [])
    rows = list(lst.values()) if isinstance(lst, dict) else (lst or [])
    rows.sort(key=lambda x: (x.get("year", 0), x.get("marketId", 0), x.get("productId", 0)))
    return {"rows": rows, "products": products, "markets": markets}


@app.get("/api/students", tags=["meta"], summary="同场学生/公司列表")
def api_students() -> dict[str, Any]:
    r = sb.get("/sandbox/student/index.jhtml")
    users = _eval_json(r.text, "mapUsers")
    rows = []
    if isinstance(users, dict):
        for uid, u in users.items():
            comp = u.get("company") or {}
            rows.append(
                {
                    "userId": int(uid),
                    "name": u.get("name"),
                    "companyId": comp.get("id"),
                    "company": comp.get("name"),
                    "status": comp.get("statusString"),
                    "cash": comp.get("cash"),
                    "period": comp.get("periodString"),
                }
            )
    rows.sort(key=lambda x: x["userId"])
    return {"students": rows}


@app.get("/api/guide", tags=["meta"], summary="新手指南文本")
def api_guide(num: int = Query(1, ge=1, le=4)) -> dict[str, Any]:
    r = sb.get("/sandbox/common/guide.jhtml", params={"num": num})
    return {"num": num, "text": _page_text(r.text), "links": re.findall(r'href="([^"]+)"', r.text)}


@app.get("/api/page", tags=["generic"], summary="获取原始页面 HTML")
def api_page(path: str = Query("/sandbox/student/index.jhtml")) -> dict[str, Any]:
    if not path.startswith("/sandbox/"):
        raise HTTPException(400, detail="path 必须以 /sandbox/ 开头")
    r = sb.get(path)
    return {
        "status": r.status_code,
        "url": str(r.url),
        "content_type": r.headers.get("content-type"),
        "length": len(r.content),
        "html": r.text,
    }


@app.post("/api/raw", tags=["generic"], summary="通用原始请求")
def api_raw(body: RawIn) -> dict[str, Any]:
    if not body.path.startswith("/sandbox/"):
        raise HTTPException(400, detail="path 必须以 /sandbox/ 开头")
    r = sb.request(body.method.upper(), body.path, params=body.params, data=body.data)
    n = _normalize(r)
    n["http_status"] = r.status_code
    n["content_type"] = r.headers.get("content-type")
    if n.get("platform_error"):
        n["text"] = r.text[:3000]
    return n


@app.get("/api/notices", tags=["state"], summary="公告/消息列表")
def api_notices() -> dict[str, Any]:
    return _normalize(sb.post("/sandbox/student/notice/list.jhtml"))


@app.post("/api/notices/send", tags=["state"], summary="发送消息给教师")
def api_notices_send(body: NoticeSendIn) -> dict[str, Any]:
    return _normalize(sb.post("/sandbox/student/notice/send.jhtml", data={"content": body.content}))


@app.get("/api/notices/state", tags=["state"], summary="是否有新通知")
def api_notices_state() -> dict[str, Any]:
    return _normalize(sb.get("/sandbox/student/notice/getNoticeState.jhtml"))


@app.get("/api/notices/download", tags=["state"], summary="通知附件下载页")
def api_notice_download(notice_id: int) -> dict[str, Any]:
    r = sb.get("/sandbox/student/notice/downloadFileIndex.jhtml", params={"noticeId": notice_id})
    out: dict[str, Any] = {
        "status": r.status_code,
        "content_type": r.headers.get("content-type"),
        "content_disposition": r.headers.get("content-disposition"),
        "length": len(r.content),
    }
    if "text" in (out["content_type"] or "") or "json" in (out["content_type"] or ""):
        out["text"] = r.text[:5000]
    return out


@app.get("/api/register", tags=["meta"], summary="注册/首次登录页面")
def api_register() -> dict[str, Any]:
    r = sb.get("/sandbox/student/register.jhtml")
    return {"status": r.status_code, "text": _page_text(r.text), "html": r.text}


@app.post("/api/logout", tags=["meta"], summary="退出登录")
def api_logout() -> dict[str, Any]:
    try:
        sb.get("/sandbox/login/logout.jhtml")
    finally:
        sb.logged_in = False
    return {"ok": True, "message": "已退出登录，后续请求将自动重新登录或使用新账号"}


# --------------------------------------------------------------------------- #
# 阶段操作
# --------------------------------------------------------------------------- #
@app.post("/api/ops/start-quarter", tags=["ops"], summary="当季开始")
def op_start_quarter() -> dict[str, Any]:
    return _finish(sb.post("/sandbox/operation/quarter/startAjax.jhtml"))


def _estimate_end_quarter(
    state: dict[str, Any] | None = None,
    penalty_reserve: int | None = None,
    depreciation_reserve: int | None = None,
) -> dict[str, Any]:
    """区分季末基础扣款与保守预留。未核实的支出不能自动当作零。单位为万元。"""
    d = _fetch_state() if state is None else state
    c = d.get("company") or {}
    rule = _get_rule()
    para = rule.get("para") or {}
    risks: list[str] = []
    items: list[dict[str, Any]] = []
    reserves: list[dict[str, Any]] = []

    def amount(value: Any, label: str) -> int:
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, str) and value.isdecimal():
            return int(value)
        risks.append(f"{label}缺失或异常")
        return 0

    def rows(key: str) -> list[dict[str, Any]]:
        records = d.get(key)
        if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
            risks.append(f"{key}数据不完整")
            return []
        return records

    def reserve(name: str, value: int, expense: int = 0) -> None:
        if value:
            reserves.append({"name": name, "amount": value, "equityCost": expense})

    period = amount(c.get("period"), "当前季度")
    quarter = period % 4 + 1
    cash = amount(c.get("cash"), "现金")
    if c.get("companyStatus") != 1 or "djjs" not in (d.get("ops") or []):
        risks.append("当前状态不允许结束季度")
    admin = amount(para.get("administrativeExpenese"), "管理费")
    items.append({"name": "行政管理费", "amount": admin})
    shops = rows("workshop")
    if len(shops) >= 3:
        reserve("厂房数量可能触发双倍管理费", admin, admin)
    for shop in shops:
        if shop.get("workshopStatus") == 2:
            # payTime 的基准未确认，保守地预留一次续租。
            rent = amount((shop.get("configWorkshop") or {}).get("rent"), "厂房租金")
            reserve("厂房续租", rent, rent)
        elif shop.get("workshopStatus") != 1:
            risks.append("厂房产权状态未知")

    lines = rows("productLine")
    if quarter == 4:
        detail = []
        for pl in lines:
            cfg = pl.get("configProductLine") or {}
            mc = amount(cfg.get("maintenanceCost"), "生产线维护费")
            detail.append({"lineId": pl.get("id"), "name": cfg.get("name"), "maintenance": mc})
        if detail:
            items.append({"name": "生产线维护费(年末)",
                          "amount": sum(x["maintenance"] for x in detail), "detail": detail})
        if period >= 4 and lines and depreciation_reserve is None:
            risks.append("请核实年末新增折旧并提供 depreciation_reserve")

    # 长贷剩余期限的单位未经实测。预留全部本金及一期利息，不依赖续贷或未来回款。
    long_principal = 0
    for loan in rows("loan"):
        principal = amount(loan.get("loanValue"), "贷款金额")
        kind = loan.get("loanType")
        if kind not in (1, 2):
            risks.append("特殊贷款利率及期限未知")
            reserve("特殊贷款本金", principal)
            continue
        if kind == 2:
            long_principal += principal
            continue
        interest = loan_interest(principal)
        reserve("短贷本金及利息", principal + interest, interest)
    interest = loan_interest(long_principal, long=True)
    reserve("长贷本金及一期利息", long_principal + interest, interest)

    prices = {m["id"]: m.get("buyingPrice") for m in rule.get("material", [])}
    for entry in rows("transport"):
        price = amount(prices.get(entry.get("productId")), "在途原料单价")
        reserve("在途原料货款", price * amount(entry.get("num"), "在途原料数量"))

    if period >= 4 and penalty_reserve is None:
        risks.append("状态快照不含订单，请核实违约金并提供 penalty_reserve")
    penalty = amount(0 if penalty_reserve is None else penalty_reserve, "违约金")
    reserve("订单违约金", penalty, penalty)
    depreciation = amount(0 if depreciation_reserve is None else depreciation_reserve, "新增折旧")
    total = sum(item["amount"] for item in items)
    equity = None
    if not d.get("financial"):
        risks.append("缺少财务数据")
    else:
        report = _build_report(d)
        if not report["balanced"]:
            risks.append("资产负债表不平衡，需核实留存收益及财务数据")
        # 报表权益已扣所得税。采购与还本只减少现金，折旧只减少权益。
        reserve("当前利润对应所得税", report["profit"]["tax"])
        equity = (report["balance"]["totalEquity"] - total - depreciation
                  - sum(r["equityCost"] for r in reserves))
        if equity < 0:
            risks.append("扣除费用后预计权益为负")
    required = total + sum(r["amount"] for r in reserves)
    if cash < required:
        risks.append(f"含预留款的现金缺口 {required - cash}W")
    return {
        "period": c.get("periodString"), "quarter": quarter, "cash": cash,
        "items": items, "estimatedTotal": total, "sufficient": cash >= total,
        "gap": max(0, total - cash), "reserves": reserves, "requiredCash": required,
        "reserveGap": max(0, required - cash), "depreciationReserve": depreciation,
        "equityAfterReserve": equity, "risks": risks, "safeToSubmit": not risks,
    }


# --------------------------------------------------------------------------- #
# 财务报表自动测算（综合费用表 / 利润表 / 资产负债表）
# --------------------------------------------------------------------------- #
LEDGER_FILE = pathlib.Path(__file__).with_name("report_ledger.json")
_ledger_lock = threading.Lock()


def _int0(v: Any) -> int:
    try:
        return int(v or 0)
    except Exception:
        return 0


def _ledger_key(d: dict[str, Any]) -> str:
    c = d["company"]
    ids = [c.get(k) for k in ("matchId", "userId", "id")]
    if any(v in (None, "") for v in ids):
        raise HTTPException(409, "缺少比赛、用户或企业标识，无法确认利润留存")
    return "v2:" + ":".join(map(str, ids))


def _ledger_year(d: dict[str, Any]) -> int:
    # 平台 period 从 0 起，避免将第一年误当作已有一年留存。
    raw = (d.get("company") or {}).get("period")
    period = int(raw) if re.fullmatch(r"[0-9]+", str(raw)) else -1
    if period < 0:
        raise HTTPException(409, "缺少经营季度，无法确认台账年度")
    # 跨年后 txbb 仍在填上一年的三张表，首季已显示新年度。
    pending = period > 0 and period % 4 == 0 and "txbb" in (d.get("ops") or [])
    return period // 4 - int(pending)


def _read_ledger() -> dict:
    try:
        data = json.loads(LEDGER_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "台账不可读，须人工核对") from exc


def _prior_history(data: dict, key: str, year: int) -> list:
    rec = data.get(key)
    hist = rec.get("history") if isinstance(rec, dict) else None
    if (not isinstance(hist, list) or len(hist) not in (year, year + 1)
            or any(not isinstance(h, dict) or h.get("year") != i
                   or type(h.get("netProfit")) is not int for i, h in enumerate(hist))):
        raise HTTPException(409, "本轮台账缺失、跨年或已回退，请核实 retained_earnings")
    return hist[:year]


def _load_retained(d: dict[str, Any]) -> int:
    year = _ledger_year(d)
    if year == 0:
        return 0
    hist = _prior_history(_read_ledger(), _ledger_key(d), year)
    return sum(h["netProfit"] for h in hist)


def _add_retained(d: dict[str, Any], net_profit: int, year: int) -> None:
    with _ledger_lock:
        data = _read_ledger()
        key = _ledger_key(d)
        # 新轮首份正式报表取代同标识旧历史。同年度重复记录不会累加。
        hist = _prior_history(data, key, year) if year else []
        hist.append({"year": year, "netProfit": int(net_profit),
                     "time": time.strftime("%Y-%m-%d %H:%M:%S")})
        data[key] = {"retained": sum(h["netProfit"] for h in hist), "history": hist}
        tmp = LEDGER_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(LEDGER_FILE)


def _build_report(d: dict[str, Any], retained_earnings: int | None = None) -> dict[str, Any]:
    """按知识库公式，从 /api/state 自动测算综合费用表、利润表、资产负债表。"""
    rule = _get_rule()
    para = rule.get("para", {})
    fin = d.get("financial", {}) or {}
    c = d.get("company", {}) or {}
    lines = d.get("productLine", []) or []
    pcfg = {int(p["id"]): p for p in rule.get("product", [])}
    mcfg = {int(m["id"]): m for m in rule.get("material", [])}

    # 1) 综合费用表
    charges = {
        "adminstrativeCost": _int0(fin.get("adminstrativeCost")),
        "adCost": _int0(fin.get("adCost")),
        "maintenanceCost": _int0(fin.get("maintenanceCost")),
        "loss": _int0(fin.get("finacialLoss")),
        "turnOverCost": _int0(fin.get("turnOverCost")),
        "rentCost": _int0(fin.get("rentCost")),
        "developingMarketCost": _int0(fin.get("developingMarketCost")),
        "developingProductCost": _int0(fin.get("developingProductCost")),
        "developingIsoCost": _int0(fin.get("developingIsoCost")),
        "informationCost": _int0(fin.get("informationCost")),
    }
    charge_total = sum(charges.values())

    # 2) 利润表
    sales = _int0(fin.get("salesAmount"))
    direct = _int0(fin.get("directCost"))
    gross = sales - direct
    before_dep = gross - charge_total
    dep = _int0(fin.get("depreiationCost"))
    before_int = before_dep - dep
    fin_cost = _int0(fin.get("interest")) + _int0(fin.get("discountCost"))
    before_tax = before_int - fin_cost
    tax_rate = float(para.get("incomeTaxRate", 25.0) or 0.0)
    tax = int(before_tax * tax_rate / 100.0 + 0.5) if before_tax > 0 else 0
    net = before_tax - tax

    # 3) 资产负债表
    cash = _int0(c.get("cash"))
    receivable = sum(_int0(r.get("receivableValue")) for r in d.get("receivable", []) or [])
    wip = sum(
        _int0((pcfg.get(pl.get("productId")) or {}).get("directCost"))
        for pl in lines
        if pl.get("status") == 3
    )
    product_inv = sum(
        _int0(p.get("inventoryNum"))
        * _int0((pcfg.get(p.get("productId")) or {}).get("directCost"))
        for p in (d.get("product", []) or [])
    )
    material_inv = sum(
        _int0(m.get("inventoryNum"))
        * _int0((mcfg.get(m.get("materialId")) or {}).get("buyingPrice"))
        for m in (d.get("material", []) or [])
    )
    total_current_asset = cash + receivable + wip + product_inv + material_inv

    workshop_val = sum(
        _int0((w.get("configWorkshop") or {}).get("buyingPrice"))
        for w in (d.get("workshop", []) or [])
        if w.get("workshopStatus") == 1
    )
    equipment = 0
    cip = 0
    for pl in lines:
        amt = _int0(pl.get("investmentAmount"))
        if pl.get("status") == 0:
            cip += amt
        else:
            equipment += amt - _int0(pl.get("depreciationExprense"))
    total_fixed_asset = workshop_val + equipment + cip
    total_asset = total_current_asset + total_fixed_asset

    loans = d.get("loan", []) or []
    short_loan = sum(_int0(l.get("loanValue")) for l in loans if l.get("loanType") == 1)
    long_loan = sum(_int0(l.get("loanValue")) for l in loans if l.get("loanType") == 2)
    special_loan = sum(_int0(l.get("loanValue")) for l in loans if l.get("loanType") not in (1, 2))
    tax_payable = tax
    total_debt = short_loan + long_loan + special_loan + tax_payable

    capital = _int0(para.get("capital")) + _int0(c.get("capital"))
    retained = retained_earnings if retained_earnings is not None else _load_retained(d)
    annual_net = net
    total_equity = capital + retained + annual_net
    total_liab_equity = total_debt + total_equity

    profit_fields = {
        "profit.sales": sales,
        "profit.directCost": direct,
        "profit.grossProfit": gross,
        "profit.comprehensiveCost": charge_total,
        "profit.profitBeforeDepreciation": before_dep,
        "profit.depreciationCost": dep,
        "profit.profitBeforeInterest": before_int,
        "profit.financialCost": fin_cost,
        "profit.profitBeforeTax": before_tax,
        "profit.tax": tax,
        "profit.annualNetProfit": net,
    }
    balance_fields = {
        "balance.cash": cash,
        "balance.receivable": receivable,
        "balance.productInProcess": wip,
        "balance.product": product_inv,
        "balance.material": material_inv,
        "balance.workshop": workshop_val,
        "balance.equipment": equipment,
        "balance.constructionInProcess": cip,
        "balance.longLoan": long_loan,
        "balance.shortLoan": short_loan,
        "balance.specialLoan": special_loan,
        "balance.tax": tax_payable,
        "balance.equity": capital,
        "balance.retainedEarning": retained,
        "balance.anualNetProfit": annual_net,
        "balance.totalDebt": total_debt,
        "balance.totalCurrentAsset": total_current_asset,
        "balance.totalFixedAsset": total_fixed_asset,
        "balance.totalEquity": total_equity,
        "balance.totalAsset": total_asset,
        "balance.total": total_liab_equity,
    }
    fields = {f"charge.{k}": v for k, v in charges.items()}
    fields["charge.total"] = charge_total
    fields.update(profit_fields)
    fields.update(balance_fields)
    difference = total_asset - total_liab_equity
    return {
        "charge": {**charges, "total": charge_total},
        "profit": {k.split(".", 1)[1]: v for k, v in profit_fields.items()},
        "balance": {k.split(".", 1)[1]: v for k, v in balance_fields.items()},
        "balanced": difference == 0,
        "difference": difference,
        "assetTotal": total_asset,
        "liabilityEquityTotal": total_liab_equity,
        "fields": {k: str(v) for k, v in fields.items()},
        "fieldCount": len(fields),
    }


@app.post("/api/ops/end-quarter", tags=["ops"], summary="当季结束（含防破产保护）")
def op_end_quarter(
    dry_run: bool = False, force: bool = False,
    penalty_reserve: int | None = None, depreciation_reserve: int | None = None,
) -> dict[str, Any]:
    """人工核对的违约金和新增折旧上界，单位万元。确认均无时可分别传 0。"""
    with sb._lock:
        state = _fetch_state()
        est = _estimate_end_quarter(state, penalty_reserve, depreciation_reserve)
        if dry_run:
            return {"ok": True, "dry_run": True, "estimate": est}
        if not force and not est["safeToSubmit"]:
            return {
                "ok": False, "refused": True,
                "message": "已阻止当季结束。" + "。".join(est["risks"]),
                "estimate": est, "state": _state_summary(state),
            }
        return _finish(sb.post("/sandbox/operation/quarter/submitEndAjax.jhtml"))


@app.get("/api/analysis/end-quarter-costs", tags=["state"], summary="季末应付款预估")
def api_end_quarter_costs(
    penalty_reserve: int | None = None, depreciation_reserve: int | None = None,
) -> dict[str, Any]:
    return _estimate_end_quarter(penalty_reserve=penalty_reserve,
                                 depreciation_reserve=depreciation_reserve)


@app.get("/api/analysis/report-preview", tags=["state"], summary="三张报表自动测算")
def api_report_preview(retained_earnings: int | None = None) -> dict[str, Any]:
    d = _fetch_state()
    rep = _build_report(d, retained_earnings)
    c = d.get("company", {}) or {}
    ops = d.get("ops", []) or []
    notes: list[str] = []
    if int(c.get("period", 0) or 0) % 4 == 3 and "djjs" in ops:
        est = _estimate_end_quarter(d)
        notes.append(
            "当前为第4季度且尚未执行当年结束：测算尚未包含结束后才入账的"
            + "、".join(f"{x['name']} {x['amount']}W" for x in est["items"])
            + "（以及折旧/所得税等）；执行当年结束后 financial 会自动更新，重新测算即可。"
        )
    rep["notes"] = notes
    rep["period"] = c.get("periodString")
    rep["year"] = c.get("year")
    return rep


@app.get("/api/analysis/balance-sheet", tags=["state"], summary="资产负债表自动测算")
def api_balance_sheet(retained_earnings: int | None = None) -> dict[str, Any]:
    d = _fetch_state()
    rep = _build_report(d, retained_earnings)
    return {
        "period": (d.get("company", {}) or {}).get("periodString"),
        "balance": rep["balance"],
        "balanced": rep["balanced"],
        "difference": rep["difference"],
        "assetTotal": rep["assetTotal"],
        "liabilityEquityTotal": rep["liabilityEquityTotal"],
    }


@app.get("/api/analysis/report-ledger", tags=["state"], summary="读取本地利润留存台账")
def api_report_ledger() -> dict[str, Any]:
    if not LEDGER_FILE.exists():
        return {"exists": False, "path": str(LEDGER_FILE), "data": {}}
    try:
        data = json.loads(LEDGER_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"exists": True, "path": str(LEDGER_FILE), "error": f"{type(exc).__name__}: {exc}"}
    return {"exists": True, "path": str(LEDGER_FILE), "data": data}


def _remaining_credit(state: dict[str, Any]) -> int:
    """按初始股本及历年净利重建上年末权益，另用页面额度交叉校验。"""
    loans = state.get("loan")
    if not isinstance(loans, list) or "txbb" in (state.get("ops") or []):
        raise HTTPException(409, "贷款明细缺失或上年报表尚未完成")
    principal = 0
    for entry in loans:
        if (not isinstance(entry, dict) or not re.fullmatch(r"[0-9]+", str(entry.get("loanValue")))
                or not re.fullmatch(r"[0-9]+", str(entry.get("loanType")))):
            raise HTTPException(409, "贷款明细不完整，无法校验授信")
        if int(entry["loanType"]) in (1, 2):
            principal += int(entry["loanValue"])
    # 当前季度新增注资不一定属于上年末权益，不将其扩大为可用额度。
    equity = INITIAL_EQUITY + _load_retained(state)
    return max(0, 3 * equity - principal)


LOAN_SUBMIT = "/sandbox/operation/loan/applyForLoanAjax.jhtml"
LOAN_RECEIPTS = BASE_DIR / "output" / "loan_receipts"


def _loan_snapshot(state: dict) -> tuple:
    company = state.get("company") or {}
    if (company.get("companyStatus") != 1 or type(company.get("cash")) is not int
            or type(company.get("period")) is not int or not isinstance(state.get("ops"), list)
            or not isinstance(state.get("loan"), list)):
        raise HTTPException(409, "现金、贷款、经营状态或操作列表不完整")
    loans = Counter()
    for row in state["loan"]:
        fields = ("loanType", "loanValue", "loanRemainder")
        if not isinstance(row, dict) or any(not re.fullmatch(r"[0-9]+", str(row.get(k))) for k in fields):
            raise HTTPException(409, "贷款明细不完整或非整数")
        loans[tuple(int(row[k]) for k in fields)] += 1
    return _ledger_key(state), company["period"], company["cash"], loans


def _loan_preflight(body: LoanIn):
    lt = _bool_to_int(body.loan_type, {"short": 1, "短贷": 1, "long": 2, "长贷": 2}, "loan_type")
    if lt not in (1, 2):
        raise HTTPException(400, detail="loan_type 只能是 short/1 或 long/2")
    if not valid_principal(body.amount):
        raise HTTPException(400, detail="长短贷金额须为至少 10W 的整数")
    if lt == 1:
        if body.years != 1:
            raise HTTPException(400, detail="短贷期限固定为1年")
        loan_page = "/sandbox/operation/loan/shortLoan.jhtml"
    else:
        if body.years not in (1, 2, 3):
            raise HTTPException(400, detail="长贷期限只能为1、2或3年")
        loan_page = "/sandbox/operation/loan/longLoan.jhtml"


    before = _fetch_state()
    key, period, cash, loans = _loan_snapshot(before)
    op = "dd" if lt == 1 else "cd"
    if op not in before["ops"]:
        raise HTTPException(409, "当前季度未开放" + OPS_META[op]["name"] + "，未提交")
    local = _remaining_credit(before)
    if body.amount > local:
        raise HTTPException(400, "长短贷合计超过上年末权益的3倍")
    # 让表单页成为提交前最后一个读请求，保持与正常页面操作相同的顺序。
    response = sb.get(loan_page)
    if response.status_code != 200:
        raise HTTPException(502, "平台贷款页读取失败，未提交")
    soup = BeautifulSoup(response.text, "html.parser")

    def number(name):
        node = soup.find(id=name) or soup.find(attrs={"name": name})
        raw = node.get("value", "").strip().replace(",", "") if node else ""
        if not re.fullmatch(r"[0-9]+", raw):
            raise HTTPException(502, "平台贷款页字段缺失或异常：" + name)
        return int(raw)

    if number("loanType") != lt:
        raise HTTPException(409, "贷款页面类型不匹配，未提交")
    limit = number("maxLoan")
    if lt == 2 and body.years > number("maxYear"):
        raise HTTPException(400, "贷款期限超过平台当前允许上限")
    if body.amount > limit:
        raise HTTPException(400, "贷款金额超过平台当前最大可贷额度")
    # 同一企业同季度同类申请只允许一次，跨进程也生效。回执不保存身份或会话。
    token = sha256(key.encode()).hexdigest()[:24]
    receipt = LOAN_RECEIPTS / f"{token}-{period}-{lt}.jsonl"
    data = {"loanAmounts": body.amount, "loanYear": body.years, "loanType": lt}
    check = {"period": period, "cash": cash, "operation": op, "pageLimit": limit,
             "credit": local, "form": data, "attempted": receipt.exists()}
    if lt == 1:
        check["interest"] = loan_interest(body.amount)
        check["repayAtMaturity"] = body.amount + check["interest"]
    return before, loan_page, receipt, check


@app.get("/api/analysis/loan-check", tags=["state"], summary="只读核对贷款窗口与额度")
def api_loan_check(amount: int, loan_type: str = "short", years: int = 1):
    with sb._lock:
        _, _, _, check = _loan_preflight(LoanIn(amount=amount, loan_type=loan_type, years=years))
        return {**check, "ok": not check["attempted"], "submitted": False}


def _loan_result(before, data, response):
    status = response.status_code if response is not None else None
    received = _normalize(response) if response is not None else {}
    kind = ("网络异常" if response is None else "重定向" if response.is_redirect else
            "登录失效" if ("登录失效" in response.text or
                         ("请重新" in response.text and "login.jhtml" in response.text)) else
            "系统错误页" if "系统发生错误" in response.text else
            "非标准回执" if "result" not in received else
            "成功回执" if received["ok"] else "拒绝回执")
    result = {"ok": False, "http_status": status, "responseKind": kind,
              "automaticRetry": False, "posting": "unverified",
              "message": "无法确认入账，禁止重发，请只读核账"}
    try:
        after = _fetch_state()
        key, period, cash, old = _loan_snapshot(before)
        newkey, newperiod, newcash, new = _loan_snapshot(after)
    except (httpx.HTTPError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
        return result
    if (key, period) != (newkey, newperiod):
        return result
    op = "dd" if data["loanType"] == 1 else "cd"
    added = list((new-old).elements())
    result.update(state=_state_summary(after), cashDelta=newcash-cash, addedLoans=added)
    if (newcash-cash == data["loanAmounts"] and not old-new and len(added) == 1
            and added[0][:2] == (data["loanType"], data["loanAmounts"])
            and added[0][2] == (4 if op == "dd" else data["loanYear"]) and op not in after["ops"]):
        result.update(ok=True, posting="confirmed", message="现金、借据和操作窗口已核实入账")
    elif newcash == cash and new == old and op in after["ops"]:
        result.update(posting="not_observed", message=f"{kind}，回读未见入账，禁止自动重发")
    return result


@app.post("/api/ops/loan", tags=["ops"], summary="申请长贷/短贷，单次提交后核账")
def op_loan(body: LoanIn) -> dict[str, Any]:
    with sb._lock:
        kind = _bool_to_int(body.loan_type, {"short":1, "短贷":1, "long":2, "长贷":2}, "loan_type")
        if kind == 1 and not ALLOW_SHORT_LOANS:
            raise HTTPException(409, "短贷未启用：请设置 SANDBOX_ALLOW_SHORT_LOANS=1 或配置 allow_short_loans=true。")
        before, page, path, check = _loan_preflight(body)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as f:
                f.write(json.dumps({"time": int(time.time()), **check}, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError as exc:
            raise HTTPException(409, "本季该类贷款已有申请记录，请只读核账，未重复提交") from exc
        except OSError as exc:
            raise HTTPException(503, "无法保存防重回执，贷款未提交") from exc
        failure = None
        try:
            response = sb.submit_loan_once(page, check["form"])
        except (httpx.HTTPError, HTTPException) as exc:
            failure = type(exc).__name__
            response = None
        result = _loan_result(before, check["form"], response)
        # 只记诊断分类，避免把平台错误页、会话或异常原文写入回执。
        if failure:
            result["exceptionType"] = failure
        else:
            result["responseBytes"] = len(response.content)
        try:
            with path.open("a", encoding="utf-8") as f:
                summary = {k:v for k,v in result.items() if k != "state"}
                f.write(json.dumps(summary, ensure_ascii=False) + "\n")
        except OSError:
            result["receiptWarning"] = "核账结果未能追加，原防重记录保留"
        return result


# --------------------------------------------------------------------------- #
# 原料 / 厂房
# --------------------------------------------------------------------------- #
@app.post("/api/ops/update-material", tags=["ops"], summary="更新原料库")
def op_update_material() -> dict[str, Any]:
    return _finish(sb.post("/sandbox/operation/material/submitUpdateMaterialAjax.jhtml"))


@app.post("/api/ops/buy-material", tags=["ops"], summary="订购原料")
def op_buy_material(body: BuyMaterialIn) -> dict[str, Any]:
    if not body.quantities:
        raise HTTPException(400, detail="quantities 不能为空，如 {\"R1\":10,\"R2\":10}")
    pairs = sorted(((_material_id(k), int(v)) for k, v in body.quantities.items()), key=lambda x: x[0])
    ids = _kv("ids", [p[0] for p in pairs])
    nums = _kv("nums", [p[1] for p in pairs])
    return _finish(
        sb.post("/sandbox/operation/material/submitBuyMaterialAjax.jhtml", data={"ids": ids, "nums": nums})
    )


@app.post("/api/ops/buy-workshop", tags=["ops"], summary="购/租厂房")
def op_buy_workshop(body: BuyWorkshopIn) -> dict[str, Any]:
    wid = _workshop_type_id(body.workshop)
    bt = _bool_to_int(body.buy_type, {"buy": 1, "买": 1, "购买": 1, "rent": 2, "租": 2, "租用": 2}, "buy_type")
    return _finish(
        sb.post("/sandbox/operation/workshop/buyWorkshopAjax.jhtml", data={"workshopId": wid, "buyType": bt})
    )


@app.post("/api/ops/dispose-workshop", tags=["ops"], summary="厂房处理")
def op_dispose_workshop(body: DisposeWorkshopIn) -> dict[str, Any]:
    dt = _bool_to_int(
        body.dispose_type,
        {"sell": 0, "卖出": 0, "买转租": 0, "buy_to_rent": 0, "rent_out": 1, "退租": 1, "rent_to_buy": 2, "租转买": 2},
        "dispose_type",
    )
    if dt not in (0, 1, 2):
        raise HTTPException(400, "厂房处理方式必须为 0、1、2")
    return _finish(
        sb.post(
            "/sandbox/operation/workshop/submitDisposeWorkshopAjax.jhtml",
            data={"workshopId": body.workshop_id, "disposeType": dt},
        )
    )


@app.post("/api/ops/discount-workshop", tags=["ops"], summary="厂房贴现")
def op_discount_workshop(body: DiscountWorkshopIn) -> dict[str, Any]:
    return _finish(
        sb.post("/sandbox/operation/workshop/submitDiscountAjax.jhtml", data={"id": body.workshop_id})
    )


@app.get("/api/ops/workshop-dispose-options", tags=["ops"], summary="厂房处理选项页")
def op_dispose_options(dispose_type: int = Query(0, ge=0, le=2)) -> dict[str, Any]:
    r = sb.get("/sandbox/operation/workshop/disposeWorkshop.jhtml", params={"disposeType": dispose_type})
    return {"dispose_type": dispose_type, "html": r.text, "text": _page_text(r.text)}


# --------------------------------------------------------------------------- #
# 生产线 / 生产
# --------------------------------------------------------------------------- #
@app.post("/api/ops/new-product-line", tags=["ops"], summary="新建生产线")
def op_new_product_line(body: NewProductLineIn) -> dict[str, Any]:
    lid = _line_type_id(body.line_type)
    pid = _product_id(body.product)
    return _finish(
        sb.post(
            "/sandbox/operation/productLine/submitNewProductLineAjax.jhtml",
            data={"workshopId": body.workshop_id, "productLineId": lid, "productId": pid},
        )
    )


@app.post("/api/ops/invest-product-line", tags=["ops"], summary="在建生产线投资")
def op_invest_product_line(body: LineIdsIn) -> dict[str, Any]:
    if not body.line_ids:
        raise HTTPException(400, detail="line_ids 不能为空")
    return _finish(
        sb.post(
            "/sandbox/operation/productLine/submitInvestProductLineAjax.jhtml",
            data={"productLineIds": _kv("", body.line_ids)},
        )
    )


@app.post("/api/ops/change-product-line", tags=["ops"], summary="生产线转产")
def op_change_product_line(body: ChangeProductLineIn) -> dict[str, Any]:
    if not body.line_ids:
        raise HTTPException(400, detail="line_ids 不能为空")
    pid = _product_id(body.product)
    return _finish(
        sb.post(
            "/sandbox/operation/productLine/submitChangeAjax.jhtml",
            data={"productLineIds": _kv("", body.line_ids), "productId": pid},
        )
    )


@app.post("/api/ops/continue-change-product-line", tags=["ops"], summary="继续转产")
def op_continue_change(body: LineIdsIn) -> dict[str, Any]:
    if not body.line_ids:
        raise HTTPException(400, detail="line_ids 不能为空")
    return _finish(
        sb.post(
            "/sandbox/operation/productLine/submitChangingAjax.jhtml",
            data={"productLineIds": _kv("", body.line_ids)},
        )
    )


@app.post("/api/ops/sell-product-line", tags=["ops"], summary="出售生产线")
def op_sell_product_line(body: LineIdsIn) -> dict[str, Any]:
    if not body.line_ids:
        raise HTTPException(400, detail="line_ids 不能为空")
    return _finish(
        sb.post(
            "/sandbox/operation/productLine/submitSellProductLineAjax.jhtml",
            data={"ids": _kv("", body.line_ids)},
        )
    )


@app.post("/api/ops/start-production", tags=["ops"], summary="开始生产")
def op_start_production(body: LineIdsIn) -> dict[str, Any]:
    if not body.line_ids:
        raise HTTPException(400, detail="line_ids 不能为空")
    return _finish(
        sb.post(
            "/sandbox/operation/production/submitStartProduceAjax.jhtml",
            data={"productLineIds": _kv("", body.line_ids)},
        )
    )


@app.post("/api/ops/develop-product", tags=["ops"], summary="产品研发")
def op_develop_product(body: DevelopProductIn) -> dict[str, Any]:
    if not body.products:
        raise HTTPException(400, detail="products 不能为空")
    pids = [_product_id(p) for p in body.products]
    return _finish(
        sb.post(
            "/sandbox/operation/production/submitDevelopProductAjax.jhtml",
            data={"productIds": _kv("", pids)},
        )
    )


# --------------------------------------------------------------------------- #
# 市场 / ISO / 应收 / 交货
# --------------------------------------------------------------------------- #
@app.post("/api/ops/develop-market", tags=["ops"], summary="市场开拓")
def op_develop_market(body: DevelopMarketIn) -> dict[str, Any]:
    if not body.markets:
        raise HTTPException(400, detail="markets 不能为空")
    ids = [_market_id(m) for m in body.markets]
    return _finish(
        sb.post(
            "/sandbox/operation/market/submitDevelopMarketAjax.jhtml",
            data={"ids": _kv("", ids)},
        )
    )


@app.post("/api/ops/develop-iso", tags=["ops"], summary="ISO 投资")
def op_develop_iso(body: DevelopIsoIn) -> dict[str, Any]:
    if not body.isos:
        raise HTTPException(400, detail="isos 不能为空")
    ids = [_iso_id(i) for i in body.isos]
    return _finish(
        sb.post(
            "/sandbox/operation/iso/submitDevelopIsoAjax.jhtml",
            data={"ids": _kv("", ids)},
        )
    )


@app.post("/api/ops/update-receivable", tags=["ops"], summary="更新应收账款")
def op_update_receivable() -> dict[str, Any]:
    return _finish(sb.post("/sandbox/operation/receivable/updateReceivableAjax.jhtml"))


@app.post("/api/ops/deliver", tags=["ops"], summary="按订单交货")
def op_deliver(body: DeliverIn) -> dict[str, Any]:
    return _finish(
        sb.post("/sandbox/operation/order/submitDeliveryAjax.jhtml", data={"orderId": body.order_id})
    )


# --------------------------------------------------------------------------- #
# 广告 / 应急采购出售 / 贴现 / 报表 / 情报
# --------------------------------------------------------------------------- #
@app.post("/api/ops/advertise", tags=["ops"], summary="投放广告")
def op_advertise(body: AdvertiseIn) -> dict[str, Any]:
    if not body.ads:
        raise HTTPException(400, detail="ads 不能为空")
    ads = []
    for a in body.ads:
        m = a.get("market", a.get("marketId"))
        p = a.get("product", a.get("productId"))
        cost = a.get("adCost", a.get("cost"))
        if m is None or p is None or cost is None:
            raise HTTPException(400, detail="每条广告需包含 market/product/adCost")
        ads.append({"marketId": _market_id(m), "productId": _product_id(p), "adCost": int(cost)})
    ads_json = json.dumps(ads, ensure_ascii=False, separators=(",", ":"))
    return _finish(
        sb.post("/sandbox/operation/ad/submitAdvertiseAjax.jhtml", data={"ads": ads_json})
    )


def _quant_pairs(quantities: dict[str, int], resolver) -> tuple[str, str]:
    pairs = sorted(((resolver(k), int(v)) for k, v in quantities.items()), key=lambda x: x[0])
    return _kv("ids", [p[0] for p in pairs]), _kv("nums", [p[1] for p in pairs])


@app.post("/api/ops/emergency-buy-material", tags=["ops"], summary="紧急采购原料")
def op_emergency_buy_material(body: QuantitiesIn) -> dict[str, Any]:
    ids, nums = _quant_pairs(body.quantities, _material_id)
    return _finish(
        sb.post(
            "/sandbox/operation/purchase/submitEmergencyBuyMaterialAjax.jhtml",
            data={"ids": ids, "nums": nums},
        )
    )


@app.post("/api/ops/emergency-buy-product", tags=["ops"], summary="紧急采购产品")
def op_emergency_buy_product(body: QuantitiesIn) -> dict[str, Any]:
    ids, nums = _quant_pairs(body.quantities, _product_id)
    return _finish(
        sb.post(
            "/sandbox/operation/purchase/submitEmergencyBuyProductAjax.jhtml",
            data={"ids": ids, "nums": nums},
        )
    )


@app.post("/api/ops/emergency-sell-material", tags=["ops"], summary="出售原料")
def op_emergency_sell_material(body: QuantitiesIn) -> dict[str, Any]:
    ids, nums = _quant_pairs(body.quantities, _material_id)
    return _finish(
        sb.post("/sandbox/operation/sell/submitSellMaterialAjax.jhtml", data={"ids": ids, "nums": nums})
    )


@app.post("/api/ops/emergency-sell-product", tags=["ops"], summary="出售产品")
def op_emergency_sell_product(body: QuantitiesIn) -> dict[str, Any]:
    ids, nums = _quant_pairs(body.quantities, _product_id)
    return _finish(
        sb.post("/sandbox/operation/sell/submitSellProductAjax.jhtml", data={"ids": ids, "nums": nums})
    )


@app.post("/api/ops/receivable-discount", tags=["ops"], summary="应收款贴现")
def op_receivable_discount(body: ReceivableDiscountIn) -> dict[str, Any]:
    return _finish(
        sb.post(
            "/sandbox/operation/discount/submitReceivableDiscountAjax.jhtml",
            data={"discount1": body.q1, "discount2": body.q2, "discount3": body.q3, "discount4": body.q4},
        )
    )


def _flatten_fields(fields: dict[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in fields.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten_fields(v, key))
        elif isinstance(v, list):
            out[key] = ",".join(str(x) for x in v)
        else:
            out[key] = "" if v is None else str(v)
    return out


def _extract_net_profit(fields: dict[str, Any]) -> int | None:
    """从手工报表字段中找年度净利润，兼容嵌套/点号 key 与平台拼写 anualNetProfit。"""
    targets = {"annualnetprofit", "anualnetprofit"}

    def walk(obj: Any, key: str = "") -> int | None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                got = walk(v, str(k))
                if got is not None:
                    return got
            return None
        leaf = key.split(".")[-1].strip().lower()
        if leaf in targets:
            try:
                return int(float(obj))
            except Exception:
                return None
        return None

    return walk(fields)


@app.post("/api/ops/submit-report", tags=["ops"], summary="提交报表")
def op_submit_report(body: ReportIn) -> dict[str, Any]:
    try:
        d = _fetch_state()
    except Exception:
        d = None
    res = _finish(
        sb.post("/sandbox/operation/report/submitReportAjax.jhtml", data=_flatten_fields(body.fields))
    )
    # 手工提交路径同样记录留存台账，避免下一年自动测算默认留存为 0；同一年去重由 _add_retained 保证。
    if res.get("ok") and d:
        net = _extract_net_profit(body.fields)
        if net is not None:
            try:
                _add_retained(d, net, _ledger_year(d))
            except (HTTPException, OSError):
                res["ledgerWarning"] = "已提交，台账未更新，请人工核对，勿重复提交"
    return res


@app.post("/api/ops/submit-report-auto", tags=["ops"], summary="自动测算并提交三张报表")
def op_submit_report_auto(
    dry_run: bool = False,
    cache_only: bool = False,
    retained_earnings: int | None = None,
) -> dict[str, Any]:
    d = _fetch_state()
    rep = _build_report(d, retained_earnings)
    if not rep["balanced"]:
        return {
            "ok": False,
            "refused": True,
            "message": (
                f"报表试算不平衡（资产合计 {rep['assetTotal']}W vs 负债权益合计 "
                f"{rep['liabilityEquityTotal']}W，差额 {rep['difference']}W），已阻止提交；"
                "可检查 retained_earnings 或 state 后再试。"
            ),
            "report": rep,
        }
    if dry_run:
        return {"ok": True, "dry_run": True, "report": rep}
    path = (
        "/sandbox/operation/report/submitReportCacheAjax.jhtml"
        if cache_only
        else "/sandbox/operation/report/submitReportAjax.jhtml"
    )
    res = _finish(sb.post(path, data=rep["fields"]))
    if res.get("ok") and not cache_only:
        try:
            _add_retained(d, int(rep["profit"]["annualNetProfit"]), _ledger_year(d))
        except (HTTPException, OSError):
            res["ledgerWarning"] = "已提交，台账未更新，请人工核对，勿重复提交"
    res["report"] = rep
    return res


@app.post("/api/ops/cache-report", tags=["ops"], summary="暂存报表")
def op_cache_report(body: ReportIn) -> dict[str, Any]:
    return _finish(
        sb.post("/sandbox/operation/report/submitReportCacheAjax.jhtml", data=_flatten_fields(body.fields))
    )


@app.get("/api/ops/report-cache", tags=["ops"], summary="读取报表暂存")
def op_report_cache() -> dict[str, Any]:
    return _normalize(sb.get("/sandbox/operation/report/getCache.jhtml"))


@app.get("/api/ops/report-form", tags=["ops"], summary="报表字段与暂存")
def op_report_form() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/report/index.jhtml")
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tag in re.findall(r"<input[^>]*>", r.text):
        m = re.search(r'name="([^"]+)"', tag)
        if not m:
            continue
        name = m.group(1)
        if name in seen:
            continue
        seen.add(name)
        idm = re.search(r'id="([^"]+)"', tag)
        valm = re.search(r'value="([^"]*)"', tag)
        fields.append(
            {"name": name, "id": idm.group(1) if idm else None, "default": valm.group(1) if valm else None}
        )
    cache = _normalize(sb.get("/sandbox/operation/report/getCache.jhtml"))
    return {"fields": fields, "count": len(fields), "cache": cache.get("body")}


@app.post("/api/ops/spy", tags=["ops"], summary="获取情报")
def op_spy(body: SpyIn) -> dict[str, Any]:
    r = sb.get("/sandbox/operation/spy/getInfo.jhtml", params={"userId": body.user_id})
    ct = r.headers.get("content-type", "")
    out: dict[str, Any] = {
        "ok": r.status_code == 200,
        "http_status": r.status_code,
        "content_type": ct,
        "content_disposition": r.headers.get("content-disposition"),
        "length": len(r.content),
    }
    if "text" in ct or "json" in ct:
        out["text"] = r.text[:4000]
        try:
            out["body"] = json.loads(r.text)
        except Exception:
            pass
    return out


@app.get("/api/ops/spy-users", tags=["ops"], summary="间谍可选学生列表")
def op_spy_users() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/spy/index.jhtml")
    users = [
        {"userId": int(uid), "name": name}
        for uid, name in re.findall(r'<option value="(\d+)">([^<]+)</option>', r.text)
    ]
    return {"users": users}


# --------------------------------------------------------------------------- #
# 订单 / 订货会 / 竞拍会
# --------------------------------------------------------------------------- #
@app.get("/api/ops/orders", tags=["orders"], summary="订单列表")
def op_orders() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/order/list.jhtml")
    orders = _eval_json(r.text, "orders")
    return {"orders": orders or [], "text": _page_text(r.text)}


@app.get("/api/ops/deliverable-orders", tags=["orders"], summary="可交货订单")
def op_deliverable_orders() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/order/delivery.jhtml")
    orders = _eval_json(r.text, "orders")
    return {"orders": orders or [], "text": _page_text(r.text)}


_ORDER_FAIR_STATUS = {0: "未开始", 1: "进行中", 2: "已结束"}
_DEFAULT_MARKETS = {1: "本地", 2: "区域", 3: "国内", 4: "亚洲", 5: "国际"}
_DEFAULT_PRODUCTS = {1: "P1", 2: "P2", 3: "P3", 4: "P4", 5: "P5"}


def _parse_order_fair_live(
    data: Any, our_user_id: int | None = None, rule: dict[str, Any] | None = None
) -> dict[str, Any]:
    """解析 getOrderFairInfoAjax 返回数据，标出我方是否轮到以及各市场实时状态。"""
    if isinstance(data, str):
        txt = data.strip()
        if txt == "over":
            return {"ok": True, "over": True, "our_user_id": our_user_id, "markets": {},
                    "our_turn": [], "our_turn_markets": [], "our": {}, "active_markets": []}
        try:
            data = json.loads(txt)
        except Exception:
            return {"ok": False, "error": "订货会实时数据不是有效 JSON", "raw": txt[:1000],
                    "our_user_id": our_user_id, "markets": {}, "our_turn": [], "our_turn_markets": []}
    if not isinstance(data, dict):
        return {"ok": False, "error": "订货会实时数据格式异常", "raw": data,
                "our_user_id": our_user_id, "markets": {}, "our_turn": [], "our_turn_markets": []}

    rule = rule or {}
    market_names = dict(_DEFAULT_MARKETS)
    product_names = dict(_DEFAULT_PRODUCTS)
    for m in rule.get("market", []) or []:
        try:
            market_names[int(m["id"])] = m.get("name", market_names.get(int(m["id"])))
        except Exception:
            pass
    for p in rule.get("product", []) or []:
        try:
            product_names[int(p["id"])] = p.get("name", product_names.get(int(p["id"])))
        except Exception:
            pass

    markets: dict[str, Any] = {}
    our: dict[str, Any] = {}
    our_turn: list[str] = []
    active: list[str] = []
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        try:
            mid = int(key)
        except Exception:
            mid = key
        status = val.get("status")
        current = val.get("user")
        is_turn = bool(our_user_id is not None and current == our_user_id and status == 1)
        users: list[dict[str, Any]] = []
        for u in val.get("users", []) or []:
            if not isinstance(u, dict):
                continue
            item = dict(u)
            item["is_us"] = bool(our_user_id is not None and u.get("userId") == our_user_id)
            if item["is_us"]:
                our[str(mid)] = {**item, "is_turn": is_turn}
            users.append(item)
        pid = val.get("product")
        orders = [dict(o) for o in (val.get("orders", []) or []) if isinstance(o, dict)]
        markets[str(mid)] = {
            "market_id": mid,
            "market": market_names.get(mid, str(mid)),
            "status": status,
            "status_text": _ORDER_FAIR_STATUS.get(status, str(status)),
            "product_id": pid,
            "product": product_names.get(pid, str(pid)),
            "seconds_left": val.get("time"),
            "current_user_id": current,
            "is_our_turn": is_turn,
            "users": users,
            "orders": orders,
        }
        if status == 1:
            active.append(str(mid))
        if is_turn:
            our_turn.append(str(mid))

    return {
        "ok": True,
        "our_user_id": our_user_id,
        "active_markets": active,
        "our_turn": our_turn,
        "our_turn_markets": [market_names.get(int(x), x) if str(x).isdigit() else x for x in our_turn],
        "our": our,
        "markets": markets,
    }


@app.get("/api/ops/order-fair-live", tags=["orders"], summary="订货会实时选单状态")
def op_order_fair_live(our_user_id: int | None = None) -> dict[str, Any]:
    """实时读取选单状态；our_user_id 不传时自动从当前账号状态读取。"""
    r = sb.get("/sandbox/operation/orderFair/getOrderFairInfoAjax.jhtml")
    n = _normalize(r)
    if not n.get("ok"):
        return {
            "ok": False,
            "http_status": r.status_code,
            "message": n.get("message") or n.get("error"),
            "body": n.get("body"),
        }
    if our_user_id is None:
        try:
            st = _fetch_state()
            uid = (st.get("company", {}) or {}).get("userId")
            our_user_id = int(uid) if uid is not None else None
        except Exception:
            our_user_id = None
    try:
        rule = _get_rule()
    except Exception:
        rule = {}
    raw = n.get("body")
    out = _parse_order_fair_live(raw, our_user_id, rule)
    out["http_status"] = r.status_code
    out["raw"] = raw
    return out


@app.post("/api/ops/select-order", tags=["ops"], summary="在当前轮次选择订单")
def op_select_order(body: SelectOrderIn) -> dict[str, Any]:
    if body.order_id <= 0:
        raise HTTPException(400, detail="order_id 必须为正整数")
    return _finish(
        sb.post("/sandbox/operation/orderFair/selectOrderAjax.jhtml", data={"orderId": body.order_id})
    )


@app.post("/api/ops/abandon-order", tags=["ops"], summary="放弃某市场剩余选单机会")
def op_abandon_order(body: AbandonOrderIn) -> dict[str, Any]:
    value = body.market if body.market is not None else body.market_id
    if value is None:
        raise HTTPException(400, detail="需要提供 market（如 本地）或 market_id（如 1）")
    market_id = _market_id(value)
    return _finish(
        sb.post("/sandbox/operation/orderFair/abandonOrderAjax.jhtml", data={"marketId": market_id})
    )


@app.get("/api/ops/order-fair", tags=["orders"], summary="订货会页面状态")
def op_order_fair() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/orderFair/index.jhtml")
    return {
        "status": r.status_code,
        "text": _page_text(r.text),
        "html": r.text,
        "ajax_endpoints": _ajax_endpoints(r.text),
    }


@app.get("/api/ops/auction-fair", tags=["orders"], summary="竞拍会页面状态")
def op_auction_fair() -> dict[str, Any]:
    r = sb.get("/sandbox/operation/auctionFair/index.jhtml")
    return {
        "status": r.status_code,
        "text": _page_text(r.text),
        "html": r.text,
        "ajax_endpoints": _ajax_endpoints(r.text),
    }
