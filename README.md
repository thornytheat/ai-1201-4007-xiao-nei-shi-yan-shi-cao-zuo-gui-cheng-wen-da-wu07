> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 校内实验室操作规程问答

校内实验室预约主管处理预约管理员查询的实验室规程和修订条款。服务产出仅引用有权且在有效期内条文的答复。
[请求与发布契约](docs/SPEC.md) · [规则和退化场景](docs/DEPTH.md)

## 本地演示

```sh
PYTHONPATH=src python3 -m labclause.cli demo
python3 -m unittest
```

演示在临时数据库中执行正常决策、业务变更、退化决策与回滚。`diagnostics` 包含来源版本、过滤原因和排序证据。

## 交班批次修订裁定

`sample_data/appointment_handover.json` 复刻“一批预约手续修订跨两本规程交班”的场景：
预约规程新稿已签准按时生效，显微镜规程新稿未签、旧条文继续在用，钥匙押金撤销已批准并到失效时间，
两本现行条文对同一手续的介质要求冲突。运行带 16 项自检的端到端脚本：

```sh
python3 scripts/run_handover_demo.py
```

脚本在 `state/handover.sqlite` 中建档、提交批次两次（第二次为原样重试，回执与首次完全相同且游标不增），
调用交班裁定并把报告写入 `state/handover-report.json`。也可以走发布入口与交班端点：

```sh
PYTHONPATH=src python3 -m labclause.cli --db state/handover.sqlite seed sample_data/appointment_handover.json
PYTHONPATH=src python3 -m labclause.cli --db state/handover.sqlite publish state/appointment-batch-envelope.json
PYTHONPATH=src python3 -m labclause.cli --db state/handover.sqlite --actor bench-desk --role lab-coordinator \
  handover state/handover-request.json
```

HTTP 侧对应 `POST /publications`（带 `idempotency_key` 的原样重试返回 200 与首次相同回执）
与运营专用的 `POST /handover`。规则要点：未签新稿不顶替旧条文；已批准撤销到失效时刻后半开拒绝引用；
现行条文对同一手续要求冲突时 `/answer` 返回 `manual-review`（原因码
`conflicting-current-requirements`），不答复可办。回归测试：`python3 -m unittest tests.test_handover_batch`。

## HTTP 服务

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:18216/healthz
curl http://127.0.0.1:18216/routes
```

Compose 使用固定时钟的演示档案，端口只绑定本机。演示请求和变更数据位于 `sample_data/lab_handbooks.json`。
决策端点是 `POST /answer`。在本地演示中可用 `Authorization: Bearer field-demo-local`。
接入真实数据时直接启动 `python3 -m labclause.api --db state/decisions.sqlite`，通过环境变量配置运营端与读取端身份，按《请求与发布契约》导入档案。

## 连续操作

`cli seed` 写入初始示例，`cli publish FILE` 发布增量（信封带 `idempotency_key` 时原样重试返回同一回执），`cli versions` 查看切换历史。
`cli answer FILE` 执行在线决策，`cli inspect FILE` 查看分模块证据，`cli handover FILE` 做交班批次裁定与检索回执对照，`cli rollback FILE` 恢复历史快照。
`FILE` 支持 `-` 作为标准输入。CLI 命令通过 `PYTHONPATH=src python3 -m labclause.cli` 调用；全局 `--db/--actor/--role` 须放在子命令之前。
