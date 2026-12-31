# 自学习协议：把静态规则变成可累积的记忆底座

规则文档不会自己更新，模型参数也不会在比赛中被训练。`memory.py` 做的事情是：让 Agent 每走一步都执行固定的学习回路，把结果写回可检索、可审计的本地记忆文件，下一步立即可用。

```text
观察实时状态 → 检索硬规则与经验 → 决策 → 执行 → 回读验证
      → 记录事件 → 反思教训 → 更新经验置信度/状态 → 重建记忆卡与手册
```

## 记忆分层

| 层级 | 位置 | 是否可学习 | 更新规则 |
|---|---|---|---|
| 硬规则与事实 | `README.md`、`docs/operations.md`、`docs/simulation.md`、`docs/rules_map.json` | 不能凭经验改写 | 只有页面/实测/规则来源确认后才带日期修订 |
| 离线模拟 | `simulator.py`、`order_pool.py` 等 | 只读参考 | 新方案另存，不覆盖旧结果 |
| 策略与经验 | `memory/lessons.json`、`memory/playbook.md` | **可学习** | 每步可新增/合并；重复验证升置信度，推翻标 `retired` |
| 事件轨迹 | `memory/episodes.jsonl` | 追加式记录 | 只追加，保留预期/实际/验证 |
| 当前短记忆 | `memory/memory_card.md` | 自动重建 | 每步记录后由 `memory.py` 生成 |

## 每步学习流程

1. **读短记忆卡**：`memory/memory_card.md`，控制在 1 页内。
2. **只读观察**：接平台时先 `GET /api/state`、`GET /api/ops`；离线时读本地模拟状态。
3. **检索**：

```bash
python memory.py retrieve --year 1 --quarter 1 --phase 决策 \
  --tags 第一年,厂房,现金 --limit 8
```

返回硬规则入口、至多三条历史案例、相关 active 经验和最近事件。需要对比备选做法时加 `--include-candidates`。历史案例取自 [策略索引](strategy/index.json)，优先匹配阶段、标签和操作码，再按年份或季度排序。历史案例不计入本轮进度，阶段为「示例」和「历史资料整理」的事件保留在流水中，但不显示在当前进度中。传入第二至六年和产品或市场名称时，会从历史汇总中返回对应数据。即使使用自定义模拟订单，历史汇总也不会改变。

原库 77 条经验中，有 16 条已在原开源版，以原有条目为基础核对。另有 59 条经脱敏改写后补入，两个非学生端条目未收录。开源版本已有的 L000016 是首年投资策略，原库同号的自动线完工经验另存为 L000078。历史编号指向原局，不能当成本地 `episodes.jsonl` 的下标。保留候选状态，即使原置信度较高也须在新局核对。

4. **决策与护栏**：先核算现金、交期、产能、扣分风险；不满足 `ops`、现金不足或存在未解释风险时暂停。
5. **执行与验证**：一次一个写操作；回读状态与回执，确认参数、扣款与 `ops` 变化；报表必须试算平衡后提交。
6. **记录**：把本步写成 JSON（模板 `memory/step_example.json`），运行：

```bash
python memory.py record --file step.json
```

必填 `year/quarter/stage/summary`；建议填全 `observation/decision/expected/actual/verification/reward/open_questions/lessons`。没有命令执行能力时可按同样结构追加 `episodes.jsonl` 并更新 `lessons.json`，随后运行 `memory.py card` 重建视图。

7. **反思与升级**：
   - 新经验默认置信度 < 0.7 为 `candidate`，不进入主记忆卡的高置信度列表；
   - 相同标题 + 触发再次被验证时自动合并：证据追加、置信度 +0.02（上限 0.95）；
   - 达到 0.7 自动转 `active`；被推翻的经验用 `python memory.py update-lesson ID --status retired` 保留；
   - 涉及硬规则冲突先记 `open_questions`，核对规则后再改标准文档。

## 为什么适合对话式 Agent

- 对话 Agent 每轮只需读 `AGENTS.md` 与 `memory/memory_card.md`，不必把全部规则塞进上下文；需要时按标签检索。
- 每步结果落盘，跨对话轮次、跨季度持续生效，不因上下文截断丢失教训。
- 全过程可追溯：`episodes.jsonl` 是原始证据，`lessons.json` 是提炼结论，`CHANGELOG.md` 是变更记录，可回滚。
- `memory.py` 只读写本地文件，不直接操作平台账号，避免“自学习”误触发写操作。

## 常用命令

```bash
# 检索（默认 Markdown，--json 给程序用）
python memory.py retrieve --year 1 --quarter 1 --phase 决策 \
  --tags 第一年,厂房,现金 --limit 8

# 记录一步并触发学习
python memory.py record --file step.json

# 查看/维护经验
python memory.py summary
python memory.py list-lessons --status active
python memory.py update-lesson L000007 --confidence 0.9 --status active --evidence "实际验证"
python memory.py card
```

## 边界

- 这是**记忆层/策略层自学习**，不是在线更新大模型权重；优点是即时、可审计、无需训练。
- `lessons.json` 的置信度来自规则式证据累积，不是统计保证；策略改动可先用离线模拟回放检验，再写入 active。
- 共享记忆中不写账号密码、Cookie、会话信息或他人个人信息。
- 历史经验用 `retired` 保留，不删除历史；新轮次状态以 `GET /api/state` 为准，不沿用旧快照。
