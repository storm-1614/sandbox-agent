# 对话式经营智能体入口（Open Source）

本仓库以**对话式 Agent 调用工具操作学生端平台**为最终形态。`docs/` 保存硬规则与说明，`memory/` 是结构化经验、事件与每步回写的自学习记忆底座。自学习协议见 `docs/self_learning.md`。

## 每次开工 / 每步先做

1. 读 `memory/memory_card.md`（短记忆卡），不要把全部记忆塞进上下文。
2. 若接入平台，先只读回读 `GET /api/state` 与 `GET /api/ops`，核对年份、季度、现金、`companyStatus` 和 `ops`。不要沿用历史快照。
3. 按当前阶段检索：

```bash
python memory.py retrieve --year 1 --quarter 1 --phase 决策 \
  --tags 第一年,现金,研发 --limit 8
```

检索结果中的 `docs/strategy/` 是历史对局复盘，按相关主题选读。涉及扩产、还款、订货会、交货核账或年报差异时，用同一命令加 `--include-candidates` 对照候选策略。先列本局与案例的不同条件，按实际订单和付款顺序重算。历史授权、旧局参数、旧事件编号均不得作为本轮事实。

需要教程时按主题读 `docs/strategy/tutorial.md`、`fairs.md` 或 `reporting.md`。分析订单和竞争时，结合本局年份加产品、市场标签检索，对照 `docs/strategy/global.md`。全场统计只作历史参照，不能替代本局公开数据。

4. 只执行当前 `ops` 允许的操作；一次一个写操作，执行后立即回读校验。报表、季末结束前先按硬规则试算/检查预留。
5. 只使用学生端接口；不要访问教师端/管理端路径或尝试越权。

## 每步结束后必须学习

把该步写成 JSON，至少包含 `year/quarter/stage/summary`、观察、决策、预期、实际、验证与 `lessons`，然后：

```bash
python memory.py record --file /path/to/step.json
```

模板见 `memory/step_example.json`。如果无法执行命令，可按同样结构追加到 `memory/episodes.jsonl` 并更新 `memory/lessons.json`，随后运行 `python memory.py card` 或手工重建记忆卡。记录要包含失败、偏差与待确认项，不要只记成功。

## 规则边界

- **硬规则/事实**：`README.md`、`docs/operations.md`、`docs/simulation.md`、`docs/rules_map.json` 为权威来源，不能凭一次体验改写；只有页面/实测确认变化后才带日期与来源修订。
- **策略/经验**：写入 `memory/lessons.json`；候选经验置信度低于 0.7 不自动进入主手册；重复验证才提升置信度。写每一步时附证据，不写账号密码、Cookie 或他人个人信息。
- 任何被推翻的经验用 `status=retired` 保留，不删除历史；历史归档只作复盘，不当当前状态。
