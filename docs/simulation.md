# 离线经营模拟

从项目根目录运行。演示只依赖 Python 标准库，不需要登录或下载数据。金额单位为万元，年份和季度从 1 起算。

## 试跑并比较竞争强度

```bash
python - <<'PY'
from simulator import Plan, simulate
from optimize import evaluate

plan = Plan()
run = simulate(plan, seed=0, trace=True)
print("季度数", len(run["history"]))
print("销量", run["sold"], "最低现金", run["low"], "违约", run["defaults"])
print("失败原因", run["failure"], "成绩", run["score"])
for scenario in ("常规", "强竞争"):
    print(scenario, evaluate(plan, range(10), scenario))
PY
```

默认方案以 P2 和三条手工线开局。演示数据下，种子 0 的常规方案完成 24 个季度，售出 14 件。比较方案时可固定种子范围，先看失败和违约，再比较最低现金、还本后最低现金、平均成绩和下十分位。场景还包括 `低价长账期`、`次年无单` 和 `无单`。

`python optimize.py --help` 可查看多轮搜索参数。完整搜索计算量较大，默认对入围方案进行至少 500 局初筛和 500 局独立验证。若有贷款档没有通过约束的候选，搜索会报错。日常试算可直接使用上面的 `evaluate`。

## 更换订单

默认由 `order_pool.py` 以固定种子生成第 2 至第 6 年的订单。每年每个产品和市场组合各有 24 张，仅用于演示。预测表从同一批订单汇总，按件数加权计算均价。竞争对手数量、广告、队列顺序和选单行为均为模拟假设。结果只能用于比较模型内的方案，不能推断参赛排名。

要用仓库附带的 1,709 张脱敏历史订单做对照，请参阅[全局数据与离线复算](strategy/global.md#离线复算)。

可将有权使用的订单保存在仓库外的 UTF-8 CSV 中，示例如下。

```csv
年份,产品,市场,数量,总价,交货期,账期,ISO
2,P2,区域,2,140,4,1,无
3,P2,本地,1,70,3,0,ISO9
```

指定文件后会完整替换演示订单，缺失的市场或年份没有订单。更改文件后重新启动 Python 进程以刷新缓存。

```bash
SANDBOX_ORDERS_CSV=/path/to/orders.csv python -c 'from order_pool import forecast; print(forecast())'
```

| 字段 | 允许值 |
| --- | --- |
| 年份、产品 | 2 至 6，P1 至 P5 |
| 市场 | 本地、区域、国内、亚洲、国际 |
| 数量、总价 | 正整数，总价为整单金额 |
| 交货期、账期 | 最晚交货季度 1 至 4，回款等待 0 至 4 季 |
| ISO | 无、ISO9、ISO14000、ISO9+ISO14000 |

## 检查跨季排产

`simulator.py` 聚合估算各年的产能和现金流。若要跟踪具体产线、共用库存、紧急采购和跨年在制品，可单独调用 `factory.py`。

```python
from factory import Line, plan

result = plan(
    [Line("A", "P2", True)],
    {(1, 4): {"A": "P2"}},
    initial_material={"R2": 1, "R3": 1},
    deliveries={(2, 1): {"P2": 1}},
    horizon=(2, 1),
)
print(result["history"][-1]["delivered"], result["rejected"])
```

工厂模块不自动回写经营模拟器或任何在线系统。启用 `emergency=True` 后，`emergency_spend` 统计紧急采购总额，`emergency_loss` 仅统计超出正常采购价的部分。
