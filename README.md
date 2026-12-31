# 创业沙盘操作智能体（sandbox-agent）

用 **Codex** 或 **DeepSeek Harness** 对话操作大学生创业模拟平台。你用中文下达经营指令，智能体在项目目录里读取规则和经验，调用 `app.py` 查询学生端、执行操作并核对结果。

[新手教程](docs/strategy/tutorial.md) · [接入智能体](#接入智能体) · [对话操作示例](#对话操作示例) · [经营知识库](#经营知识库) · [离线模拟](#离线模拟)

> 仅支持学生账号的学生端接口，不包含教师端 / 管理端功能。请只在获得许可的账号与环境中使用。

## 成果展示

截至第六年末，21 队在 12 家在营企业的经营排行榜上**从第 7 名升至第 3 名**，得分 **5553.75 分**。第六年报表 43 项全部正确。

![第六年经营结果截图，21 队在经营排行榜上位列第三](docs/images/year-6-ranking.png)

## 接入智能体

**只需在项目根目录打开 Codex 或 DeepSeek Harness，无需另开终端运行沙盘服务。** 智能体可以用 Python 直接调用 `app.py` 中的函数，由它们登录学校的沙盘平台。下面以 Linux / macOS 为例。

### 1. 首次配置学生账号和依赖

首次使用时安装依赖并创建配置文件。已有 `config.json` 时跳过复制。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.json config.json
```

用编辑器打开 `config.json`，填写学生端账号。假如登录页是 `https://school.example.org/sandbox/login/login.jhtml`，配置如下。

```json
{
  "url": "https://school.example.org",
  "username": "你的学生账号",
  "password": "你的学生密码"
}
```

以后只需从项目根目录启动对话工具。智能体使用 `.venv/bin/python` 执行命令。

### 2. 选择一个对话工具

已安装并配置好工具时，直接执行对应的启动命令。首次通过 npm 安装需先准备 Node.js，DeepSeek Harness 需要 24.9.0 或更高版本。

| 对话工具 | 首次安装 | 在项目根目录启动 | 首次使用 |
|---|---|---|---|
| Codex CLI | `npm install -g @openai/codex` | `codex` | 按提示登录，在终端里发送下方指令 |
| DeepSeek Harness | `npm install -g @deepseek-ai/dsh` | `dsh web` | 打开终端提示的网页，在「设置 → 模型」配置 DeepSeek API 密钥，点击「选择工作区」，添加并选中项目根目录，新建会话 |

智能体需要能读取项目文件、执行本地 Python 命令并联网访问学校的学生端。若工具请求权限，按提示核对命令和目标地址。学生账号由 `app.py` 从配置中读取，模型凭据在对话工具里配置，两者都无需发到聊天框。

## 对话操作示例

**第一条消息先查状态。** 把下面这段发到 Codex 或 DeepSeek Harness 的对话框里。新开会话或中途接手时也可以用它。

```text
请按照项目根目录的 AGENTS.md 操作，先读 memory/memory_card.md。
用 .venv/bin/python 导入 app，在同一进程里依次调用 app.api_state() 和
app.api_current_ops()，对应 GET /api/state 和 GET /api/ops。不用启动本地服务。
告诉我公司名、当前年份和季度、现金、companyStatus，以及可用操作的中文含义。
按实际阶段用 .venv/bin/python memory.py retrieve 检索经验，对照 docs/operations.md，
给出下一步建议和现金风险。这次只查询，不提交任何经营操作，不修改文件。
```

**核对公司和季度后，再授权具体动作。** 例如，只有看到 `djks`（当季开始）且决定开季时，才发送下面这条。

```text
只执行一次“当季开始”。先重新查询状态和可用操作，如果公司或季度变化、
公司未在经营，或 ops 里没有 djks，就停下说明原因。
满足条件时调用一次 app.op_start_quarter()，随后立即调用 app.api_state()
和 app.api_current_ops() 回读验证。对比操作前后的 mainStep、现金和可用操作。结果不明确时不要重发。
按 AGENTS.md 将本步结果记入本地经营记忆，然后停下，不贷款、不采购、不过季。
```

**后续可以直接围绕经营目标提问。**

| 场景 | 可以发给智能体的指令 |
|---|---|
| 制定开局方案 | 根据现有现金，比较两套厂房、产线和研发方案，列出每季支出与最低现金余额。只做规划。 |
| 订货会选单 | 只看公开订单，按库存、产能、交期和账期筛选能交付的订单，列出推荐顺序，先别选单。 |
| 季末检查 | 用 `app.api_end_quarter_costs()` 查询季末费用，再用 `app.op_end_quarter(dry_run=True)` 试算，列出预留资金和未确认风险，不正式过季。 |
| 年末报表 | 用 `app.api_report_preview()` 试算报表，核对留存收益和资产负债平衡，先别提交。 |

每次实际操作都应单次提交、立即回读。可用操作代码见[操作手册](docs/operations.md)，经验记录流程见[自学习协议](docs/self_learning.md)。

## 经营知识库

### 从教程开始

1. [第一次经营沙盘](docs/strategy/tutorial.md)讲首页、每季度按钮顺序、交接、异常处理和离线练习。
2. [订货会与竞拍会](docs/strategy/fairs.md)用算例演示广告顺位、市场接力、放弃和超时的影响，以及如何填写报价。
3. [三张年报怎么填](docs/strategy/reporting.md)逐项讲解 43 个字段、税务差异与第六年核对结果。

### 用全局数据做判断

[全局数据与复算方法](docs/strategy/global.md)提供 1,709 张历史订单、125 个年度市场与产品组合、75 组资格统计和 6 次全场匿名汇总。指定年份及产品或市场标签，检索结果会列出历史订单数、均价、现款及双证要求。离线模拟可选用这批订单，默认仍用演示数据。

```bash
.venv/bin/python memory.py retrieve --year 5 --quarter 1 --phase 广告 --tags P3,本地,亚洲,国内 --limit 3
```

### 按经营问题查案例

遇到具体问题可以直接问智能体，例如「第五年第三季交货后，为什么没有新增应收？先查历史案例，再核对本局，别重复交货。」旧局有一笔 427 万的应收并入同账期的 100 万，界面只显示合计 527 万。核对前后金额、合同状态和库存变化，就能判断是否真的漏记。

| 要做的决策 | 先看哪份资料 |
|---|---|
| 第一年选产品、租厂、建线，比较得分和最差结果 | [四种开局与跨年还本](docs/strategy/opening.md) |
| 核算物料、转产、紧急采购，查旧教材与实盘差异 | [参数对照与排产](docs/strategy/parameters.md) |
| 选投放市场、看顺位、抢单失败后重新选单 | [广告、订货会与回款](docs/strategy/orders.md) |
| 贷款未入账、贴现、季末现金不足、跨年三表不平 | [现金与报表排错](docs/strategy/finance.md) |
| 从第五年六单履约到第六年七单 30 件，复算扩产及回款延迟 | [终局实战复盘与可运行排产示例](docs/strategy/endgame.md) |

在项目根目录可离线检索。以下命令会同时列出相关规则、历史案例和待验证经验。

```bash
.venv/bin/python memory.py retrieve --year 5 --quarter 3 --phase 交货 --tags 应收,合并 --include-candidates --limit 5
.venv/bin/python memory.py retrieve --year 6 --quarter 3 --phase 排产 --tags 扩产,回款,自动线 --include-candidates --limit 5
```

初始版本收录 **76 条结构化经验**，其中 23 条默认参与检索，53 条保留为候选。去掉 `--include-candidates` 可隐藏候选条目。历史案例独立展示，原事件编号仅供追溯。使用前核对本局规则、现金、交期和可用操作。原始对局流水与账户资料不随仓库分发。

## 亮点：自学习记忆闭环

规则文档是静态的，而本项目的记忆底座让 Agent 每走一步都变得更有经验：

```text
读短记忆卡 → 只读回读状态/ops → 检索规则与经验 → 决策 → 执行单个操作
      → 回读验证 → 记录本步事件 → 提炼/升级经验 → 重建记忆卡与手册
```

- `memory.py` 提供 `retrieve` / `record` / `card` / `playbook` 等命令；
- `memory/lessons.json` 是结构化经验，`memory/episodes.jsonl` 是追加式事件轨迹；
- 新经验默认 `candidate`，重复验证后才升级为 `active`，被推翻的经验标 `retired` 保留；
- `memory/memory_card.md` 是每一步只加载一页的短上下文；
- 详细协议见 [docs/self_learning.md](docs/self_learning.md)。

## 功能

| 模块 | 说明 |
|---|---|
| `app.py` | FastAPI 服务：把平台学生端页面操作封装成 REST API（自动登录、会话失效重登、贷款单次提交与回读核账、季末防破产保护、报表自动测算） |
| `memory.py` | 自学习记忆层：规则检索、经验记录与置信度升级、记忆卡/手册生成 |
| `simulator.py` / `optimize.py` | 六年离线经营模型与方案搜索（不需要登录平台） |
| `order_pool.py` / `factory.py` / `loan_rules.py` | 订单池与选单估计、跨季排产、贷款计息规则 |
| `docs/` | 操作手册、离线模拟说明、自学习协议、硬规则索引 |
| `tests/` | 离线单元测试（全部使用本地替身，不访问平台） |

## 可选的本地 HTTP 服务

如果要用浏览器查看操作台，或让其他程序通过 HTTP 调用接口，可以在项目根目录运行以下命令。

```bash
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

打开[操作台](http://127.0.0.1:8000/)或[接口文档](http://127.0.0.1:8000/docs)。如需同时检查平台登录和本地服务，在另一个终端运行 `.venv/bin/python check_connectivity.py --strict-local`。直接调用 Python 函数时无需检查本地端口。

## 配置参考

环境变量（优先级高于 `config.json`）：

| 变量 | 说明 |
|---|---|
| `SANDBOX_CONFIG` | 配置文件路径，默认 `config.json` |
| `SANDBOX_URL` | 平台根地址（服务访问 `<url>/sandbox/...`） |
| `SANDBOX_USER` / `SANDBOX_PASS` | 学生账号 / 密码 |
| `SANDBOX_ALLOW_SHORT_LOANS` | 是否允许通过 API 提交短贷，默认 `1`；设为 `0` 可关闭 |
| `SANDBOX_MEMORY_DIR` | 自学习记忆目录，默认 `memory/` |
| `SANDBOX_ORDERS_CSV` | 离线模拟使用的自定义订单 CSV（默认使用演示订单） |

## 离线模拟

离线模拟只依赖 Python 标准库，不需要登录或下载数据：

```bash
python - <<'PY'
from simulator import Plan, simulate
from optimize import evaluate

plan = Plan()
run = simulate(plan, seed=0, trace=True)
print("季度数", len(run["history"]), "最低现金", run["low"],
      "违约", run["defaults"], "成绩", run["score"])
for scenario in ("常规", "强竞争"):
    print(scenario, evaluate(plan, range(10), scenario))
PY
```

详见 [docs/simulation.md](docs/simulation.md)。

## 测试

```bash
python -m pytest -q
```

测试覆盖：状态机与季末保护、贷款单次提交与核账、订货会选单解析、报表台账、离线模拟与自学习记忆层；全部使用本地替身，不访问真实平台。

## 安全与边界

- **只支持学生端**：`SandboxClient` 会拒绝 `/sandbox/teacher/`、`/sandbox/manager/`、`/sandbox/privilege/` 等教师端/管理端路径。
- **不保存凭据到仓库**：`config.json` 已加入 `.gitignore`；`output/`、`report_ledger.json`、日志等运行产物也不入库。
- 请遵守所在平台的使用规则，不要用自动化接口进行越权访问或修改他人数据。
- 离线模拟采用演示订单，结果只用于比较模型内的方案，不能推断真实比赛排名。

## 目录结构

```text
.
├── app.py                 # 学生端 REST 操作封装
├── memory.py              # 自学习记忆层
├── simulator.py           # 六年离线经营模拟
├── optimize.py            # 方案搜索
├── order_pool.py          # 订单池/选单估计（默认演示数据）
├── factory.py             # 跨季排产与紧急采购
├── loan_rules.py          # 贷款计息/本金规则
├── docs/
│   ├── operations.md      # 接口、状态机、报表与季末保护
│   ├── simulation.md      # 离线模拟说明
│   ├── strategy/          # 历史案例、策略手册与检索索引
│   ├── self_learning.md   # 自学习协议
│   └── rules_map.json     # 硬规则索引（供 memory.py retrieve 使用）
├── memory/                # 自学习记忆（经验与流水需备份，卡片和手册可重建）
│   ├── lessons.json
│   ├── episodes.jsonl
│   ├── memory_card.md
│   ├── playbook.md
│   └── step_example.json
└── tests/
```
