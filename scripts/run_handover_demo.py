#!/usr/bin/env python3
"""交班批次修订演示与自检脚本。

完整执行任务叙述中的业务闭环：

1. 从规程发布入口（``BenchDesk.publish``，与 HTTP ``POST /publications``、
   CLI ``publish`` 同一入口）提交一批预约手续修订；
2. 原样重试同一批，验证幂等：不新增游标、回执与首次完全相同；
3. 在交班时刻 ``at`` 裁定每条修订是否按时生效（已签准 / 新稿未签 /
   已批准撤销到期）；
4. 用同一问答链路对照检索结果：跨规程现行要求冲突 -> manual-review；
   到期撤销条文 -> 拒绝引用；
5. 把批次信封、交班请求与对照报告写入 ``state/``（该目录已被 gitignore）。

用法：

    .venv/bin/python scripts/run_handover_demo.py
    # 或
    PYTHONPATH=src python3 scripts/run_handover_demo.py
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from labclause.engine import BenchDesk, sample_actor  # noqa: E402

FIXTURE_PATH = ROOT / 'sample_data' / 'appointment_handover.json'
STATE_DIR = ROOT / 'state'
DB_PATH = STATE_DIR / 'handover.sqlite'
BATCH_PATH = STATE_DIR / 'appointment-batch-envelope.json'
REQUEST_PATH = STATE_DIR / 'handover-request.json'
REPORT_PATH = STATE_DIR / 'handover-report.json'

VERDICT_LABELS = {
    'effective-on-time': '按时生效（已签准且在有效期内）',
    'held-unsigned-draft': '暂缓：新稿未签，旧条文继续在用',
    'not-yet-effective': '未到生效时间',
    'revision-rejected': '修订被驳回',
    'revoked-at-expiry': '已批准撤销到达失效时间，问答拒绝引用',
    'revocation-scheduled': '撤销已批准，尚未到失效时间',
    'revocation-unapproved': '撤销尚未批准',
    'invalid-event': '无效事件',
}


def load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))


def reset_database() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for suffix in ('', '-wal', '-shm'):
        path = Path(str(DB_PATH) + suffix)
        if path.exists():
            path.unlink()


def main() -> int:
    fixture = load_fixture()
    expected = fixture['expected']
    actor = sample_actor(fixture)
    clock = lambda: fixture['clock']  # noqa: E731
    reset_database()
    desk = BenchDesk(DB_PATH, clock)
    desk.seed(fixture)

    batch = deepcopy(fixture['batch'])
    first = desk.publish(batch)
    retry = desk.publish(deepcopy(batch))
    cursor_after_retry = desk.store.status()['cursor']
    timeline = desk.store.timeline()

    handover_request = {
        'at': fixture['handover']['at'],
        'batch': batch,
        'queries': fixture['handover']['queries'],
    }
    BATCH_PATH.write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding='utf-8')
    REQUEST_PATH.write_text(json.dumps(handover_request, ensure_ascii=False, indent=2), encoding='utf-8')

    report = desk.handover(handover_request, actor)

    boundary = {
        'before_revocation': desk.decide(fixture['boundary_queries']['before_revocation'], actor),
        'revocation_boundary': desk.decide(fixture['boundary_queries']['revocation_boundary'], actor),
        'before_batch_visible': desk.decide(fixture['boundary_queries']['before_batch_visible'], actor),
        'main_at_handover': desk.decide(fixture['request'], actor),
        'studio_at_handover': desk.decide(fixture['handover']['queries'][1], actor),
    }

    checks = verify(fixture, first, retry, cursor_after_retry, timeline, report, boundary)
    artifact = {
        'fixture': str(FIXTURE_PATH.relative_to(ROOT)),
        'database': str(DB_PATH.relative_to(ROOT)),
        'first_receipt': first,
        'retry_receipt_identical': first == retry,
        'cursor_after_retry': cursor_after_retry,
        'timeline': timeline,
        'handover_report': report,
        'boundary_decisions': {
            name: {
                'status': answer['status'],
                'checks': answer['checks'],
                'citations': [item['id'] for item in answer['items']],
                'receipt': answer['receipt'],
            }
            for name, answer in boundary.items()
        },
        'checks': checks,
        'all_checks_passed': all(item['ok'] for item in checks),
    }
    REPORT_PATH.write_text(json.dumps(artifact, ensure_ascii=False, indent=2, allow_nan=False),
                           encoding='utf-8')
    print_summary(first, report, boundary, checks)
    print(f'\n报告已写入 {REPORT_PATH.relative_to(ROOT)}')
    print(f'批次信封: {BATCH_PATH.relative_to(ROOT)}')
    print(f'交班请求: {REQUEST_PATH.relative_to(ROOT)}')
    return 0 if artifact['all_checks_passed'] else 1


def verify(fixture, first, retry, cursor_after_retry, timeline, report, boundary) -> list[dict]:
    expected = fixture['expected']
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str = '') -> None:
        checks.append({'check': name, 'ok': bool(ok), 'detail': detail})

    record('batch published at expected cursor', first['cursor'] == expected['batch_cursor'],
           f"cursor={first['cursor']}")
    record('retry receipt identical to first', first == retry,
           'raw receipt objects equal' if first == retry else 'receipts differ')
    record('retry did not create another cursor', cursor_after_retry == expected['retry_cursor']
           and len(timeline) == expected['retry_cursor'],
           f'cursor={cursor_after_retry}, timeline={len(timeline)}')

    verdicts = {v['record_id']: v['verdict'] for v in report['verdicts']}
    for record_id, wanted in expected['verdicts'].items():
        record(f'verdict {record_id} == {wanted}', verdicts.get(record_id) == wanted,
               f'actual={verdicts.get(record_id)}')

    main = boundary['main_at_handover']
    record('conflicting current requirements -> manual-review',
           main['status'] == expected['main_query_status']
           and expected['conflict_reason'] in main['checks'],
           f"status={main['status']} checks={main['checks']}")
    conflict = (main.get('details') or {}).get('conflict') or {}
    parties = [p['record_id'] for p in conflict.get('parties', [])]
    record('conflict parties are the two handbooks current clauses',
           parties == expected['conflict_parties']
           and conflict.get('dimension') == expected['conflict_dimension'],
           f'dimension={conflict.get("dimension")} parties={parties}')
    record('conflict answer carries no citable items', main['items'] == [],
           f'items={[i["id"] for i in main["items"]]}')

    studio = boundary['studio_at_handover']
    studio_items = studio['items']
    record('signed studio revision is cited at handover',
           studio['status'] == expected['studio_query_status']
           and any(i['id'] == 'apmt-studio' and i['updated'] == expected['studio_cited_updated']
                   for i in studio_items),
           f"status={studio['status']} items={[(i['id'], i['updated']) for i in studio_items]}")

    deposit_handover = [i['id'] for i in boundary['main_at_handover']['items']]
    deposit_boundary = [i['id'] for i in boundary['revocation_boundary']['items']]
    deposit_before = [i['id'] for i in boundary['before_revocation']['items']]
    record('approved revocation refused at/after expiry (17000)',
           'apmt-deposit' not in deposit_boundary
           and 'apmt-deposit' not in deposit_handover,
           f'at17000={deposit_boundary} at18000_main={deposit_handover}')
    record('revocation clause still citable before expiry (16999)',
           'apmt-deposit' in deposit_before, f'items={deposit_before}')

    pre = boundary['before_batch_visible']
    record('before batch visibility both old paper clauses answer normally',
           pre['status'] == 'answer-with-current-procedure'
           and {'apmt-booking', 'apmt-imaging'} <= {i['id'] for i in pre['items']},
           f"status={pre['status']} items={[i['id'] for i in pre['items']]}")

    handover_search = report['search']
    record('handover reconciliation ran all queries', len(handover_search) == len(fixture['handover']['queries']),
           f'queries={len(handover_search)}')
    record('handover decision blocks next-shift auto accept',
           report['decision']['action'] == 'manual-review'
           and report['decision']['next_shift_may_accept'] is False,
           json.dumps(report['decision'], ensure_ascii=False))
    return checks


def print_summary(first, report, boundary, checks) -> None:
    print('=' * 78)
    print('交班批次修订裁定（固定时钟 t=18000）')
    print('=' * 78)
    print(f"批次 {report['batch_id']}  发布游标 cursor={first['cursor']}  "
          f"digest={first['digest'][:16]}…")
    for verdict in report['verdicts']:
        label = VERDICT_LABELS.get(verdict['verdict'], verdict['verdict'])
        books = verdict.get('book') or '-'
        print(f"  #{verdict['position']} [{verdict['action']:7s}] {verdict['record_id']:<14} "
              f"{books:<10} -> {verdict['verdict']:<24} {label}")
        for reason in verdict['reasons']:
            print(f'        · {reason}')
    for conflict in report['conflicts']:
        parties = ' vs '.join(f"{p['record_id']}({p['book']}/{p['value']})"
                              for p in conflict['parties'])
        print(f"  ⚠ 冲突 {conflict['kind']} {conflict['procedure']}.{conflict['dimension']}: {parties}")
    print('-' * 78)
    for name, answer in boundary.items():
        print(f"  {name:<26} {answer['status']:<28} "
              f"refs={[i['id'] for i in answer['items']]} checks={answer['checks']}")
    print('-' * 78)
    for check in checks:
        mark = 'PASS' if check['ok'] else 'FAIL'
        print(f"  [{mark}] {check['check']} {check['detail']}")
    failed = [c for c in checks if not c['ok']]
    print('=' * 78)
    print(f'自检结果：{len(checks) - len(failed)}/{len(checks)} 通过')
    if failed:
        print('失败项：' + '; '.join(c['check'] for c in failed))


if __name__ == '__main__':
    raise SystemExit(main())
