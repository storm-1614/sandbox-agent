# 操作接口与经营规则

本文件是学生端操作 API 与平台经营规则的硬规则入口。实现见 `app.py`；接口以运行时 `GET /api/catalog`、`GET /api/state` 与平台页面为准。

## 1. 统一约定

- 本地服务默认 `http://127.0.0.1:8000`，平台根地址由 `SANDBOX_URL` / `config.json` 的 `url` 配置。
- 只支持学生端路径；`SandboxClient` 会拒绝 `/sandbox/teacher/`、`/sandbox/manager/`、`/sandbox/privilege/` 等教师端/管理端路径。
- 业务操作接口返回：

```json
{
  "ok": true,
  "http_status": 200,
  "result": "true",
  "message": "",
  "body": "",
  "state": {
    "company": "公司名",
    "period": "第1年1季度",
    "periodIndex": 0,
    "year": 0,
    "mainStep": 1,
    "cash": 650,
    "status": "正在经营",
    "companyStatus": 1,
    "ops": ["cd", "djks"]
  }
}
```

- `ok` 为 `false` 时，`message` 通常是平台中文原因（如“现金不足”“非法操作”“您已破产”）。平台返回非 JSON（通常是 500 错误页）时，响应包含 `platform_error: true` 与 `text` 片段。
- 名称与 ID 均可传入（原料 `R1=1..R4=4`；产品 `P1=1..P5=5`；市场 `本地=1..国际=5`；ISO `ISO9000=1, ISO14000=2`；厂房/线型 ID 以 `/api/meta` 当前返回为准）。优先传名称。
- 列表参数直接传 JSON 数组/对象，API 内部会转成平台要求的逗号尾格式。
- 所有业务操作均应**单次执行、执行后回读** `GET /api/state` 核对 `ops`、现金与关键资产变化。

## 2. `ops` 状态机

`GET /api/state` 与 `GET /api/ops` 返回当前允许的操作列表。常见编码：

| op | 含义 | 对应 API | 说明 |
|---|---|---|---|
| `dhh` | 参加订货会 | `GET /api/ops/order-fair-live`、`POST /api/ops/select-order`、`POST /api/ops/abandon-order` | 只读查看轮次与公开广告，轮到我方时选单 |
| `jph` | 参加竞拍会 | `GET /api/ops/auction-fair` | 提交端点以页面为准 |
| `cd` | 申请长贷 | `POST /api/ops/loan`（`loan_type: "long"`） | 1～3 年，至少 10W |
| `dd` | 申请短贷 | `POST /api/ops/loan`（`loan_type: "short"`） | 固定 1 年，至少 10W；`ALLOW_SHORT_LOANS` 可关闭 API 提交 |
| `djks` | 当季开始 | `POST /api/ops/start-quarter` | 推进 `mainStep` |
| `gxyl` | 更新原料库 | `POST /api/ops/update-material` | 支付到货原料款并入库 |
| `ddyl` | 订购原料 | `POST /api/ops/buy-material` | 到货才付款；每季一次 |
| `gzcf` | 购/租厂房 | `POST /api/ops/buy-workshop` | `buy` 或 `rent` |
| `xjscx` | 新建生产线 | `POST /api/ops/new-product-line` | 受厂房容量限制 |
| `zjscx` | 在建生产线续投 | `POST /api/ops/invest-product-line` | 每季一次 |
| `scxzc` / `jxzc` | 转产 / 继续转产 | `POST /api/ops/change-product-line`、`/api/ops/continue-change-product-line` | 按页面字段 |
| `csscx` | 出售生产线 | `POST /api/ops/sell-product-line` | 按残值收款，差额计损失 |
| `kssc` | 开始生产 | `POST /api/ops/start-production` | 需同时满足：空闲线、已研发、原料足、现金足 |
| `gxysk` | 更新应收账款 | `POST /api/ops/update-receivable` | 账期减 1 并收现到期款 |
| `jh` | 按订单交货 | `POST /api/ops/deliver` | 库存不足会失败 |
| `cfcl` | 厂房处理 | `POST /api/ops/dispose-workshop` | 卖出/退租/租转买 |
| `cpyf` | 产品研发 | `POST /api/ops/develop-product` | **每季度都要调用**才会推进 |
| `ktsc` | 市场开拓 | `POST /api/ops/develop-market` | 仅第 4 季度 |
| `isotz` | ISO 投资 | `POST /api/ops/develop-iso` | 仅第 4 季度 |
| `djjs` | 当季结束 | `POST /api/ops/end-quarter` | 带防破产保护，支持 `dry_run` / `force` |
| `txbb` | 填写报表 | `GET /api/analysis/report-preview`、`POST /api/ops/submit-report-auto` | 试算平衡后再提交 |
| `tfgg` | 投放广告 | `POST /api/ops/advertise` | 年初按市场与产品投放 |

随时可做（不受 `ops` 限制）：应收款贴现、紧急采购原料/产品、出售库存、厂房贴现、订单信息、公告/消息。订货会公开信息只读查询用 `GET /api/ops/order-fair-live`。

## 3. 关键经营规则

- 每年 4 个季度，6 年 24 赛季制（以当前平台规则为准）；**第一年没有订货会**。
- 当季结束扣行政管理费（每季）；第 4 季度末（年末）还会计提维护费、租金、折旧、违约罚款、所得税等。**现金不足时点当季结束会直接破产**，须先查看 `GET /api/analysis/end-quarter-costs` 与 `dry_run` 结果。
- 开始生产条件：生产线空闲、产品已研发完成、原料充足、现金足够（每条线扣加工费与 1 个原料）。
- 产品研发每季度都要再次提交；市场开拓/ISO 仅在 Q4 出现。
- 订单只接可交付的；交货期、账期、BOM、原料提前期按平台规则与订单页面核对。

## 4. 贷款与核账

- 短贷（`loan_type=short`）固定 1 年，长贷（`loan_type=long`）1～3 年，金额为至少 10W 的整数。
- 申请前可只读调用 `GET /api/analysis/loan-check?amount=...&loan_type=...&years=...` 预检窗口与额度。
- 正式提交前会检查：当前 `ops` 是否开放、合并授信上限、页面字段 `maxLoan` / `maxYear`、同企业同季度同类型的本地防重记录。
- 先写入独占意图回执，再单次 POST；**不自动重发**，返回 `posting=confirmed` 才算入账；`not_observed` / `unverified` 时停止并只读核账。
- 通用 `/api/raw` 禁止代发贷款路径（409）。

## 5. 报表自动测算

`GET /api/analysis/report-preview` 按平台 43 字段生成三张表，`balanced = (totalAsset == total)` 时 `POST /api/ops/submit-report-auto` 才会提交；成功后会把当年净利润写入本地 `report_ledger.json` 台账，供下年留存收益判断。

- 综合费用表取 `financial` 累计项并求和；
- 利润表：`grossProfit = sales - directCost`，逐项扣费用、折旧、利息/贴现后计所得税；
- 资产负债表：现金、应收、在制品、成品、原料、厂房（仅购买）、设备净值、在建工程、长短贷、应交税金、权益与留存；
- 跨年后填写上年报表时需核对台账与 `retained_earnings`，避免默认留存为 0 或不平衡。
- 注意平台字段拼写：`anualNetProfit`、`depreiationCost`、`adminstrativeCost` 等。

## 6. 季末保护

`POST /api/ops/end-quarter` 默认先检查现金、权益与未核实风险，不通过返回 `refused: true` 与 `estimate`；`dry_run=true` 只估算；`force=true` 才强制结束（有直接破产风险）。可传 `penalty_reserve`、`depreciation_reserve` 核实新增费用。保护只覆盖季末接口，其他操作仍需 Agent 自行核对。

## 7. 常用接口速查

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| POST | `/api/login` | 登录/切换账号 `{username?, password?}` |
| GET | `/api/state` / `/api/ops` | 完整状态 / 当前可操作项 |
| GET | `/api/catalog` / `/api/rule` / `/api/meta` | 操作目录 / 规则 / 名称↔ID |
| GET | `/api/market-forecast` | 市场预测 |
| GET | `/api/notices` / `/api/notices/state` / `/api/notices/download` | 公告与附件 |
| POST | `/api/ops/*` | 各类经营操作（见状态机表与 `/api/catalog`） |
| GET | `/api/analysis/end-quarter-costs` | 季末应付款预估 |
| GET | `/api/analysis/report-preview` / `/api/analysis/balance-sheet` | 三张表 / 资产负债表测算 |
| GET | `/api/analysis/loan-check` | 贷款只读预检 |
| POST | `/api/ops/submit-report-auto` | 自动测算并提交报表 |
| GET | `/api/ops/order-fair-live` | 订货会实时公开状态 |
| GET | `/api/page?path=/sandbox/...` | 获取学生端原始页面 |
| POST | `/api/raw` | 学生端通用原始请求（受路径限制） |

## 8. 使用原则

1. 读 `memory/memory_card.md` 与 `GET /api/state`、`GET /api/ops` 再决策；
2. 一次只做一个写操作，每步回读验证；
3. 不确定时停手并记录 `open_questions`，不要盲目重试或强制过季；
4. 硬规则以平台页面、规则数据与本文档为准；经验在 `memory/lessons.json` 中迭代。
