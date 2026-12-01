# 业务接口与发布契约

`POST /answer` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。
`POST /answer/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /answer/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。
`POST /handover` 接收交班核对请求（`at`、内联 `batch` 或已知 `batch_id`、可选 `queries`），
返回逐条修订裁定、跨规程冲突与每条查询的回执对照，需要运营角色。
`POST /publications/batch` 与 `POST /publications` 同契约，是批次发布的别名入口。

## 发布、批次裁定与回滚

`POST /publications` 需要 `expected_cursor`、`effective` 和 `patch`。
`records` 用于全量档案，`changes` 接收包含 `action`、`id`、`at` 的记录级事件。`upsert` 另带 `record`。
档案记录需要 `id`、`label`，可带 `begin`、`until`、`updated`、`text`、`tags`、`roles` 与 `meta`。
发布游标单调递增。SQLite 事务并发比较当前游标。冲突返回 409，运营员可查看 `GET /versions` 后重提。
回滚请求提供 `expected_cursor`、`generation`、`effective`。回滚产生新游标，保留中间发布历史。
回执包含游标、来源摘要、原因码、匹配证据和实际业务行动。需要转人工时 `status` 为 `manual-review`。

### 批次幂等重试

批次信封可带 `idempotency_key`（兼容 `idem_key`、`dedup_key`、`batch_id`、`batch.id`）。
首次发布成功后，键与信封内容指纹、完整回执一起持久化在 `batch_receipts`。
原样重试同一信封时**不新增游标、不重复发布**，HTTP 返回 `200` 且回执与首次逐字段相同
（CLI/库调用 `BenchDesk.publish` 直接得到同一回执；`publish_ex` 额外返回 `replayed`）。
同一幂等键携带不同内容返回 400。不带幂等键的信封仍走 `expected_cursor` 乐观并发契约：
重复提交返回 409（既有行为不变）。

### 规程分册、签准与生效裁定

修订事件与记录可携带（事件顶层、记录顶层或 `meta` 中均可）：

- `book` / `handbook`：规程分册标识（如 `HB-BOOK`、`HB-IMAGING`）；同一道手续可横跨多本规程。
- `procedure`：手续键（如 `microscope-reservation`），冲突按此分组。
- 签准状态 `approval` / `signoff` / `signoff_state`，取值归一为 `signed|approved|...`（已签准）、
  `pending|unsigned|draft|new-draft|未签|草稿|新稿`（未签）、`rejected|驳回`；
  可配 `signed_at` / `approved_at`。没有任何签准标记的现行档案条文视为已发布、已签准。
- 结构化要求断言 `meta.requirements`，形如 `{"dimension":"intake_medium","value":"online"}`
  或 `"intake_medium=online"`。
- 撤销事件可带 `approval:"approved"` 与失效时间 `effective_at`（兼容 `invalid_at`/`expires_at`/`until`，
  缺省取事件 `at`）。

发布回执的 `batch` 块（以及 `POST /handover` 报告）在裁定时刻 `handover_at`（缺省取 `effective`）
给出每条事件的结论码：

| 结论码 | 含义 |
|---|---|
| `effective-on-time` | 已签准且处于生效窗口，按时成为当前条文 |
| `held-unsigned-draft` | 新稿未签/被驳回：选择器回退到上一个已签准的有效版本，旧条文继续在用 |
| `not-yet-effective` | 签准或生效时间晚于裁定时刻 |
| `revision-rejected` / `revocation-unapproved` | 修订或撤销被驳回/未批准，不产生效力 |
| `revoked-at-expiry` | 已批准撤销到达失效时间（半开区间，`at >= invalid_at` 即生效） |
| `revocation-scheduled` | 撤销已批准但尚未到失效时间 |
| `invalid-event` | 事件无法解析 |

选择器（`handbook_revisions.selection.choose_source`）只选“截至查询时刻已时间准入、
签准有效、在半开有效期内、未被到期撤销”的最新版本；未签新稿不会顶替旧条文。

### 问答安全裁定

决策链路在排序后、封口前执行两道安全闸（`labclause.handover.conflicts`）：

1. **撤销引用防护**：被引用条文若存在已批准且到达失效时间的撤销，引用被拒绝，
   答复为 `manual-review`，`checks` 含 `approved-revocation-refused`。撤销条文在候选选择阶段
   即被剔除，检索与引用都不会出现。
2. **跨规程要求冲突**：实际引用的现行条文若对同一 `procedure` 的同一单值维度断言不同取值
   （结构化断言）、存在显式 `conflicts_with` 声明，或文本上出现保守的同主题对立信号
   （如 `paper/electronic` 介质、`requires signed` 与 `does not require signed`），
   答复为 `manual-review`，`checks` 含 `conflicting-current-requirements`，
   `details.conflict` 给出冲突维度与各方条文（记录、分册、章节、取值）。
   冲突时不产出任何引用项，因此不会答复“可办”。

`POST /handover` 的 `reconciliation` 把每条修订与各查询的引用/冲突方/撤销拦截证据对齐，
`decision.next_shift_may_accept` 仅在无冲突时为真。

### 交班场景档案

`sample_data/appointment_handover.json` 是完整的两本规程交班场景
（已签准的预约规程新稿按时生效、显微镜规程新稿未签致旧纸质要求继续、
钥匙押金条文已批准撤销在 17000 失效、两本现行要求在 18000 冲突）。
运行 `python3 scripts/run_handover_demo.py` 可在 `state/` 下重建数据库、
两次提交同一批次验证幂等，并写出 `state/handover-report.json` 与 16 项自检结果。
对应回归测试见 `tests/test_handover_batch.py`。

## 身份与部署

`OPERATOR_KEY` 提供运营密钥。`READER_KEYS` 为 JSON 对象，键是读取密钥，值形如 `{"id":"reader-01","roles":["membership"]}`。
`--sample` 会加载演示角色和固定时钟，供本机操作。服务接收最大 512 KB 的请求体。持久化文件启用 SQLite WAL。
具体的档案字段、查询、变更与业务状态可以查看本工程自带的数据文件。
