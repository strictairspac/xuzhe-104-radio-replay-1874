# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组；始终同时核对固定样例，可带 spot_checks（≤2000 行） |
| POST | /v1/check | 与 /v1/preview 相同的值班核对入口，返回 fixed/spot 分组、去重计数和带组名的比例 |
| GET | /v1/checks | after、limit，返回历史值班核对报告（check_runs） |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段；固定样例任一不中恒返回 409，require_match 时主提交组也须全中 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

值班核对的抽查行使用 `spot_checks: [[query, expected_top_id], ...]`（最多 2000 行；
也接受 `{"query": ..., "expected": ...}` 对象）。同一 `[query, expected]` 行重跑只计一次，
`groups.fixed`（固定样例）与 `groups.spot`（本周抽查）分别给出 `label`、`rows`、
`unique`、`duplicates`、`matched`、`total`、`ratio`、`passed` 和 `cases`；
顶层 `ratio_basis` 与中文 `summary` 写明命中比例计算自哪一组查询。
发布时固定样例任一未中即返回 409（`details.reason=fixed_samples_failed`），
`details.report` 保留完整核对结果，旧 generation 不变；`GET /v1/checks` 可查询已保留的核对记录。
