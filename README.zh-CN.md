# Burn Replay 中文说明

将历史请求总数/失败数按固定时间桶导出CSV，在本地回放双窗口SLO burn-rate告警，比较两套策略的逐点状态和触发时段。Python 3.11+、MIT、运行时零第三方依赖，无需部署Prometheus。

```sh
git clone https://github.com/KanadeK/burn-replay.git
cd burn-replay
python -m venv .venv
# 按当前 shell 的标准方式激活 .venv。
python -m pip install .
burn-replay examples/incident.csv --policy examples/policy.toml
burn-replay examples/incident.csv --policy examples/policy.toml --compare examples/candidate.toml --timeline timeline.csv --format json
```

示例是明确标注的合成事件：基线预热3次、健康5次、触发4次；候选增加120秒持续条件后等待2次、触发2次。CSV时间线记录每次评估及窗口计数，使用后可以删除。

CSV表头为 `end,total,bad`，每行表示 `[end-step,end)` 内事件增量，不能传累计counter或已算好的百分比。时间必须带时区且为整秒，行严格递增并对齐Unix epoch网格。缺失桶不是0；观测到的 `0,0` 也不同于缺失。

计算使用精确有理数：`sum(bad)/sum(total)/(1-objective)`。长短窗口都必须严格大于阈值；相等不触发。只有完整观测且窗口总事件数为正才能判断健康。历史不足、缺失和无流量分别标记为unknown，不能据此宣称恢复。

`objective` 与 `burn_rate` 必须在TOML中写成带引号的十进制字符串。窗口和持续时间均为步长整数倍。`for_seconds` 从首次满足条件的评估开始计时，错误或未知会重置等待；未知不会冻结旧的firing状态。参数、输入边界和所有限制详见 [英文README](README.md)。

默认只生成报告；`--fail-on-firing` 或 `--fail-on-unknown` 可使退出码变为1，后者也包含正常预热。输入/文件错误为2。报告含时间、规则名和汇总计数，分享前请审阅。首版不执行PromQL，不处理counter重置或模拟Alertmanager，不发送通知。

卸载：`python -m pip uninstall burn-replay`；删除可选 `timeline.csv`，按需停用并移除专用 `.venv`。程序没有后台任务或持久缓存。
