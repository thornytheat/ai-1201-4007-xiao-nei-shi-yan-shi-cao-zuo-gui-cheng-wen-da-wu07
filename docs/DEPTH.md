# 业务模块与运行边界

## 功能模块

| 模块 | 业务模块 | 功能 | 核心代码 | 单元测试 |
|---|---|---|---|---|
| M1 | lab_followup | 解析请求、约束与可检索词 | `src/labclause/lab_followup/interpretation.py` | `tests/test_lab_followup.py` |
| M2 | handbook_revisions | 按发布时钟选择当前版本 | `src/labclause/handbook_revisions/selection.py` | `tests/test_handbook_revisions.py` |
| M3 | clause_windows | 编制候选与来源证据 | `src/labclause/clause_windows/ranking_signals.py` | `tests/test_clause_windows.py` |
| M4 | bench_roles | 过滤不符合执行约束的记录 | `src/labclause/bench_roles/restrictions.py` | `tests/test_bench_roles.py` |
| M5 | answer_sources | 择优与明确降级 | `src/labclause/answer_sources/ordering.py` | `tests/test_answer_sources.py` |
| M6 | cited_response | 产出操作回执并汇总 | `src/labclause/cited_response/outcome.py` | `tests/test_cited_response.py` |

## 退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| TRAP-45 | 组合字符、全角符号与 Emoji 混排 | 重写前后无法定位原文 | 保留原文 Unicode 区间 | `src/labclause/lab_followup/service.py` | `tests/test_lab_followup.py::TestRequest::test_unicode_offsets` |
| TRAP-42 | 未来记录已到达但还未生效 | 提前参与结果 | 在读视图和候选来源按事件时间裁剪 | `src/labclause/handbook_revisions/selection.py` | `tests/test_handbook_revisions.py::TestEdition::test_future_record_is_absent_at_query_time` |
| TRAP-26 | 旧游标与新游标竞争发布 | 覆盖当班变更 | 事务内对比游标并拒绝旧写入 | `src/labclause/handbook_revisions/service.py` | `tests/test_handbook_revisions.py::TestEdition::test_stale_publication_is_rejected` |
| TRAP-54 | 规则或档案切换后复用旧检索结果 | 用旧来源生成新回执 | 当前来源摘要与可见列表共同标识，发布和回滚重算 | `src/labclause/handbook_revisions/selection.py` | `tests/test_handbook_revisions.py::TestEdition::test_version_replay_restores_old_index` |
| TRAP-43 | 召回源空集 | 除零或误发一个兜底条目 | 明确零覆盖与空召回 | `src/labclause/clause_windows/service.py` | `tests/test_clause_windows.py::TestCandidate::test_empty_corpus_remains_defined` |
| TRAP-23 | 临时限制结束时刻 | 相邻窗口被重复禁用 | 使用半开窗口 | `src/labclause/bench_roles/contracts.py` | `tests/test_bench_roles.py::TestGate::test_half_open_control_window` |
| TRAP-19 | 全局和单记录限制同时命中 | 规则顺序改变处理结果 | 统一按阶段过滤并对结果归因 | `src/labclause/bench_roles/service.py` | `tests/test_bench_roles.py::TestGate::test_overlapping_rules_are_order_independent` |
| TRAP-53 | 长短和空查询混合批请求 | 候选统计相互影响 | 独立计算候选和排序证据 | `src/labclause/cited_response/service.py` | `tests/test_cited_response.py::TestWorkflow::test_online_and_separate_batch_agree` |

## 交班批次裁定边界（预约手续修订批）

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| HANDOVER-1 | 一批修订横跨两本规程，一本新稿已签准、另一本新稿未签 | 未签新稿顶替旧条文，或已签准改动被拖着不生效 | 逐条裁定 `effective-on-time` / `held-unsigned-draft`；选择器跳过 pending/rejected 版本并回退到上一个已签准有效版本，无签准标记的旧档案默认已签准 | `src/labclause/handover/adjudication.py`、`src/labclause/handbook_revisions/selection.py` | `tests/test_handover_batch.py::HandoverBatchCase::test_batch_adjudicates_each_revision_at_handover`、`test_signed_takes_effect_unsigned_keeps_old_clause` |
| HANDOVER-2 | 已批准撤销携带失效时间，交班时刻到达边界 | 到期条文仍被引用 | 撤销索引按半开窗口 `invalid_at <= at` 生效；候选选择阶段剔除，封口前再做引用防护，答复 `manual-review` / `approved-revocation-refused` | `src/labclause/handover/conflicts.py`、`src/labclause/handbook_revisions/selection.py` | `tests/test_handover_batch.py::test_approved_revocation_is_refused_at_expiry_boundary` |
| HANDOVER-3 | 两本规程现行条文对同一手续的要求冲突（如介质 online vs paper） | 冲突下仍答复可办 | 结构化维度冲突 + 显式声明 + 保守文本对立检测；命中即 `manual-review` / `conflicting-current-requirements` 且无引用项 | `src/labclause/handover/conflicts.py`、`src/labclause/engine.py::_safety_decision` | `tests/test_handover_batch.py::test_cross_handbook_conflict_forces_manual_review`、`test_text_opposition_conflict_is_detected_without_structured_tags` |
| HANDOVER-4 | 原样重试整批修订（含相同 `idempotency_key` 与信封） | 重复发布、游标前进、回执不一致 | `batch_receipts` 持久化键+内容指纹+回执；同键同内容回放首次回执（HTTP 200），同键异内容 400；无键信封保留 409 游标契约 | `src/labclause/ledger.py`、`src/labclause/engine.py::publish_ex`、`src/labclause/api.py` | `tests/test_handover_batch.py::test_identical_retry_returns_same_receipt_without_republish`、`HandoverHttpCase::test_http_batch_publish_retry_and_handover` |
| HANDOVER-5 | 交班时对照回执与检索结果 | 裁定与实际问答脱节 | `POST /handover` 复用同一 `decide` 链路，输出逐条裁定、冲突证据、查询回执与 `reconciliation` 观察角色 | `src/labclause/engine.py::handover`、`src/labclause/handover/service.py` | `tests/test_handover_batch.py::test_handover_report_reconciles_receipts_and_search`；`scripts/run_handover_demo.py` 16 项自检 |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。
