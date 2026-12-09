# 变更发布

导入采用按记录单调递增的序列号。同序列重放只允许内容完全相同。撤回使用 withdrawn=true。
把一页的 ceiling 和返回的 after 带到下一页，可以稳定遍历一次相同的草稿输入区间。

线上返回 generation、revision 和 snapshot，可复核实际使用的发布、策略和文档快照。
预览在同一事务上读取草稿输入和策略。发布可以比较 expected_high_water、expected_checksum 或 expected_preview_checksum。
同时指定 examples 和 require_match=true 时，发布要求每条业务样例命中预期首条结果。
发生写竞争时，先读当前发布，再由操作人决定是否重新提交。

回滚使用目标历史版本的成员范围，在里面使用现行记录和现行策略。已撤回的数据继续保持撤回。

可观察查询把命中结果挂到当时的 generation。回执只接受实际曝光的条目及同一身份，重复事件计一次。

如果导入草稿或回滚后的在线成员范围与输入不一致，业务操作返回版本冲突。发布员明确发布后，业务操作才会继续。

## 发布前值班核对（固定样例 + 本周抽查）

`POST /v1/preview` 与 `POST /v1/check`（CLI：`python3 -m app check <payload.json>`）
对同一个候选策略核对两组查询，报告中每组都带自己的名称、中文标签和命中比例：

- `fixed` / 固定样例：内置 `DEMOS` 回归集，每次核对都强制执行，不接受调用方省略。
- `spot` / 本周抽查：请求体 `spot_checks`（兼容 `spot_examples`、`spot_queries`、
  `duty_checks`、`queries` 等别名）携带的抽查行，最多 2000 行；行形状为
  `[query, expected_top_id]`，也接受 `{"query": ..., "expected": ...}` 对象或裸 query。
- 旧字段 `examples` 仍作为独立的「提交查询行」组保留，顶层 `matched/total/cases`
  继续锚定该组；未提供 `examples` 时锚定 `spot`；两者都没有时锚定固定样例。

去重与比例口径：

- 核对行的身份是规范化后的 `[query, expected_top_id]`（键顺序无关）。
  同一条核对行重跑任意次只评估、只计数一次；组内 `rows` 是原始行数，
  `unique` 是去重后行数，`duplicates` 是被合并的重跑行数。
- 组内 `matched/total/ratio` 一律按去重后的唯一核对行计算，因此同一批查询
  重跑或重复提交不会抬高命中比例。
- 每条比例都带 `group`/`label`（以及顶层 `ratio_basis` 和中文 `summary`），
  明确写清算的是「固定样例」还是「本周抽查」（或「提交查询行」）。
  两组通过状态不一致时，`summary` 会同时列出两组结果并说明比例不可合并解读。

上线闸门与失败保留：

- 固定样例只要有一条不中，`POST /v1/publish` 一律返回 409
  （`fixed_samples_failed`，消息含「固定样例」），与是否提交抽查、是否设置
  `require_match` 无关。冲突 `details` 携带完整分组报告 `report`、失败用例和各组比例。
- `require_match=true` 时，主提交组（`examples` 优先，否则 `spot`）也必须全部命中，
  否则按原有 `Draft failed requested release checks` 冲突拒绝。
- 发布在单个 SQLite 写事务内完成核对与 CAS 切换；被拒绝时事务回滚，
  旧版节目（live generation、发布快照与检索结果）保持不变。
- 每次预览、成功发布以及被闸门拒绝的发布，其核对报告都会写入 `check_runs` 表；
  被拒绝的报告在独立事务中落库，不受发布回滚影响。`GET /v1/checks`
  （CLI：`python3 -m app checks`）可按游标读取历史核对结果。

性能与资源：2000 条抽查查询在标准演示数据上核对耗时远低于 10 秒
（含进程启动的 CLI 实测约 0.2 秒），峰值常驻内存约 30 MiB，满足
≤10 秒、≤128 MiB 的值班约束；去重发生在评估之前，重复重跑几乎不增加开销。

并发提交：核对与发布、发布与发布同时提交时，SQLite `BEGIN IMMEDIATE` 串行化写事务，
发布仍以 `expected_generation` 做比较并交换；并发的两个发布只有一个能推进 generation，
另一个收到 409 `Publication changed`。HTTP 服务的请求并发上限与 SQLite busy timeout
（10 秒）保证长核对期间的并发提交不会被立即拒绝。
