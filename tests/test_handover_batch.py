"""交班批次修订的验收测试。

覆盖任务叙述中的四条硬约束：

1. 一批预约手续修订经发布入口提交后，交班时刻逐条裁定哪些按时生效
   （已签准生效、新稿未签则旧条文继续、已批准撤销到期失效）；
2. 已批准撤销到达失效时间后，问答拒绝引用该条文（半开边界）；
3. 现行条文对同一手续的要求跨规程冲突时，不得答复可办；
4. 原样重试同一批修订不得重复发布，回执与首次相同（幂等）。
"""

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from labclause.domain import InputError, RevisionConflict
from labclause.engine import BenchDesk, sample_actor
from labclause.api import credentials, server
from labclause.handbook_revisions.selection import choose_source
from labclause.handover.conflicts import detect_conflicts
from labclause.handover.contracts import Clause, Requirement

FIXTURE_PATH = Path(__file__).resolve().parents[1] / 'sample_data' / 'appointment_handover.json'


class HandoverBatchCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))

    def setUp(self):
        self.scratch = TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.db_path = Path(self.scratch.name) / 'handover.sqlite'
        self.desk = BenchDesk(self.db_path, lambda: self.fixture['clock'])
        self.desk.seed(self.fixture)
        self.actor = sample_actor(self.fixture)
        self.batch = deepcopy(self.fixture['batch'])

    def publish_batch(self, batch=None):
        return self.desk.publish(deepcopy(self.batch if batch is None else batch))

    def chosen_at(self, at):
        frame, _head = self.desk.store.frame(at)
        chosen, reading = choose_source(frame, SimpleNamespace(at=at))
        return frame, chosen, reading

    def handover_request(self, queries=None):
        return {'at': 18000, 'batch': deepcopy(self.batch),
                'queries': self.fixture['handover']['queries'] if queries is None else queries}

    # ---- 1. 逐条裁定 -------------------------------------------------------

    def test_batch_adjudicates_each_revision_at_handover(self):
        receipt = self.publish_batch()
        self.assertEqual(receipt['cursor'], self.fixture['expected']['batch_cursor'])
        report = receipt['batch']
        self.assertEqual(report['adjudicated_at'], self.fixture['handover']['at'])
        verdicts = {item['record_id']: item for item in report['verdicts']}
        for record_id, verdict in self.fixture['expected']['verdicts'].items():
            self.assertEqual(verdicts[record_id]['verdict'], verdict, record_id)
        self.assertEqual(report['summary']['total'], 4)
        self.assertEqual(report['effective_record_ids'], ['apmt-booking', 'apmt-studio'])
        self.assertEqual(report['held_unsigned_ids'], ['apmt-imaging'])
        self.assertEqual(report['revoked_ids'], ['apmt-deposit'])
        self.assertTrue(any(c['dimension'] == 'intake_medium' for c in report['conflicts']))
        self.assertEqual(receipt['decision_summary']['action'], 'manual-review')
        self.assertFalse(receipt['decision_summary']['next_shift_may_accept'])

    def test_signed_takes_effect_unsigned_keeps_old_clause(self):
        self.publish_batch()
        _frame, chosen, reading = self.chosen_at(18000)
        current = {record.key: record.updated for record in chosen}
        self.assertEqual(current['apmt-booking'], 14000)   # 已签新稿生效
        self.assertEqual(current['apmt-studio'], 14000)    # 已签新稿生效
        self.assertEqual(current['apmt-imaging'], 1000)     # 未签新稿被跳过，旧条文继续
        held = {(item['record'], item['revision_updated']) for item in reading['held_drafts']}
        self.assertIn(('apmt-imaging', 14000), held)
        # 诊断检索保留排序证据，可对照回执核对新稿与旧稿
        diagnostics = self.desk.diagnostics(self.fixture['request'], self.actor)
        ranked = {row['id']: row for row in diagnostics['ranking']['results']}
        self.assertIn('apmt-booking', ranked)
        self.assertIn('apmt-imaging', ranked)

    # ---- 2. 幂等重试 -------------------------------------------------------

    def test_identical_retry_returns_same_receipt_without_republish(self):
        first = self.publish_batch()
        second = self.desk.publish(deepcopy(self.batch))
        self.assertEqual(second, first)
        self.assertEqual(self.desk.store.status()['cursor'], 2)
        self.assertEqual(len(self.desk.store.timeline()), 2)
        receipt, replayed = self.desk.publish_ex(deepcopy(self.batch))
        self.assertTrue(replayed)
        self.assertEqual(receipt, first)
        # 服务重启后幂等回执仍可复现，且不新增游标
        restarted = BenchDesk(self.db_path, lambda: self.fixture['clock'])
        after_restart = restarted.publish(deepcopy(self.batch))
        self.assertEqual(after_restart, first)
        self.assertEqual(restarted.store.status()['cursor'], 2)
        self.assertEqual(len(restarted.store.timeline()), 2)

    def test_idempotency_key_reuse_with_different_payload_is_rejected(self):
        self.publish_batch()
        changed = deepcopy(self.batch)
        changed['effective'] = 15000
        with self.assertRaisesRegex(InputError, 'idempotency key'):
            self.desk.publish(changed)
        self.assertEqual(self.desk.store.status()['cursor'], 2)

    def test_keyless_duplicate_still_follows_optimistic_cursor_contract(self):
        keyless = deepcopy(self.batch)
        keyless.pop('idempotency_key', None)
        keyless.pop('batch_id', None)
        keyless['batch'] = {}
        self.desk.publish(keyless)
        with self.assertRaises(RevisionConflict):
            self.desk.publish(deepcopy(keyless))
        self.assertEqual(self.desk.store.status()['cursor'], 2)

    # ---- 3. 撤销到期拒绝引用 ----------------------------------------------

    def test_approved_revocation_is_refused_at_expiry_boundary(self):
        self.publish_batch()
        before = self.desk.decide(self.fixture['boundary_queries']['before_revocation'], self.actor)
        boundary = self.desk.decide(self.fixture['boundary_queries']['revocation_boundary'], self.actor)
        handover_query = self.desk.decide(self.fixture['handover']['queries'][2], self.actor)
        self.assertIn('apmt-deposit', [item['id'] for item in before['items']])
        self.assertNotIn('apmt-deposit', [item['id'] for item in boundary['items']])
        self.assertEqual(boundary['status'], 'manual-review')
        self.assertNotIn('apmt-deposit', [item['id'] for item in handover_query['items']])
        report = self.desk.handover(self.handover_request(queries=[]), self.actor)
        deposit = next(v for v in report['verdicts'] if v['record_id'] == 'apmt-deposit')
        self.assertEqual(deposit['verdict'], 'revoked-at-expiry')
        self.assertEqual(report['revoked_ids'], ['apmt-deposit'])

    # ---- 4. 跨规程冲突不得答复可办 ----------------------------------------

    def test_cross_handbook_conflict_forces_manual_review(self):
        self.publish_batch()
        answer = self.desk.decide(self.fixture['request'], self.actor)
        self.assertEqual(answer['status'], 'manual-review')
        self.assertIn('conflicting-current-requirements', answer['checks'])
        self.assertEqual(answer['items'], [])
        conflict = answer['details']['conflict']
        self.assertEqual(conflict['dimension'], 'intake_medium')
        self.assertEqual([p['record_id'] for p in conflict['parties']],
                         ['apmt-booking', 'apmt-imaging'])
        self.assertEqual({p['book'] for p in conflict['parties']}, {'HB-BOOK', 'HB-IMAGING'})

    def test_no_conflict_before_signed_revision_becomes_visible(self):
        answer = self.desk.decide(
            self.fixture['boundary_queries']['before_batch_visible'], self.actor)
        self.assertEqual(answer['status'], 'answer-with-current-procedure')
        ids = {item['id'] for item in answer['items']}
        self.assertIn('apmt-booking', ids)
        self.assertIn('apmt-imaging', ids)

    def test_signed_unrelated_revision_still_answers(self):
        self.publish_batch()
        answer = self.desk.decide(self.fixture['handover']['queries'][1], self.actor)
        self.assertEqual(answer['status'], 'answer-with-current-procedure')
        self.assertEqual([(i['id'], i['updated']) for i in answer['items']],
                         [('apmt-studio', 14000)])

    def test_handover_report_reconciles_receipts_and_search(self):
        self.publish_batch()
        report = self.desk.handover(self.handover_request(), self.actor)
        self.assertEqual(len(report['search']), 3)
        by_record = {row['record_id']: row for row in report['reconciliation']}
        studio = by_record['apmt-studio']
        self.assertTrue(any(obs['role'] == 'cited' and obs['query_index'] == 1
                            for obs in studio['observations']))
        booking = by_record['apmt-booking']
        imaging = by_record['apmt-imaging']
        self.assertTrue(any(obs['role'] == 'conflict-party' for obs in booking['observations']))
        self.assertTrue(any(obs['role'] == 'conflict-party' for obs in imaging['observations']))
        deposit = by_record['apmt-deposit']
        self.assertTrue(all(obs['role'] != 'cited' for obs in deposit['observations']))
        self.assertEqual(report['receipt']['cursor'], 2)
        self.assertTrue(report['receipt']['receipt_cursor_matches_view'])
        self.assertEqual(report['decision']['action'], 'manual-review')

    # ---- 5. 冲突检测器的纯单元行为 ----------------------------------------

    def test_text_opposition_conflict_is_detected_without_structured_tags(self):
        left = Clause(key='a', label='A', text='Reservation requires a signed booking sheet.',
                      section='S1', book='B1', book_label='', procedure='proc-x')
        right = Clause(key='b', label='B',
                       text='Reservation does not require a signed booking sheet anymore.',
                       section='S2', book='B2', book_label='', procedure='proc-x')
        conflicts = detect_conflicts((left, right))
        self.assertTrue(any(c.dimension == 'booking-signature' for c in conflicts))

    def test_structured_same_value_is_not_conflict_but_different_value_is(self):
        paper_a = Clause(key='a', label='A', text='x', section='S1', book='B1', book_label='',
                         procedure='proc-y',
                         requirements=(Requirement('medium', 'paper'),))
        paper_b = Clause(key='b', label='B', text='y', section='S2', book='B2', book_label='',
                         procedure='proc-y',
                         requirements=(Requirement('medium', 'paper'),))
        self.assertEqual(detect_conflicts((paper_a, paper_b)), [])
        online_c = Clause(key='c', label='C', text='z', section='S3', book='B3', book_label='',
                          procedure='proc-y',
                          requirements=(Requirement('medium', 'online'),))
        conflicts = detect_conflicts((paper_a, online_c))
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].dimension, 'medium')


class HandoverHttpCase(HandoverBatchCase):
    """通过真实 HTTP 路由验证发布入口、幂等状态码与交班端点授权。"""

    def start_server(self):
        instance = server(self.desk, credentials({}, self.fixture), '127.0.0.1', 0)
        worker = Thread(target=instance.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        worker.start()
        self.addCleanup(instance.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(instance.shutdown)
        return instance

    def http(self, service, suffix, body=None, key='field-demo-local', extra_headers=None):
        content = None if body is None else json.dumps(body).encode()
        headers = {'Content-Type': 'application/json',
                   'Authorization': f'Bearer {key}'}
        if extra_headers:
            headers.update(extra_headers)
        target = Request(f'http://127.0.0.1:{service.server_port}{suffix}', data=content,
                         headers=headers)
        opener = build_opener(ProxyHandler({}))
        try:
            response = opener.open(target, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_http_batch_publish_retry_and_handover(self):
        service = self.start_server()
        status, health = self.http(service, '/healthz')
        self.assertEqual(status, 200)
        self.assertEqual(health['cursor'], 1)  # seed only
        first_status, first = self.http(service, '/publications', self.batch)
        self.assertEqual(first_status, 201)
        self.assertEqual(first['cursor'], 2)
        retry_status, retry = self.http(service, '/publications', deepcopy(self.batch))
        self.assertEqual(retry_status, 200)  # 幂等回放
        self.assertEqual(retry, first)
        _, health = self.http(service, '/healthz')
        self.assertEqual(health['cursor'], 2)
        alias_status, alias = self.http(service, '/publications/batch', deepcopy(self.batch))
        self.assertEqual(alias_status, 200)
        self.assertEqual(alias['cursor'], 2)
        handover_body = {'at': 18000, 'batch': self.batch,
                         'queries': self.fixture['handover']['queries']}
        status, report = self.http(service, '/handover', handover_body)
        self.assertEqual(status, 200)
        self.assertEqual(report['decision']['action'], 'manual-review')
        self.assertEqual(len(report['verdicts']), 4)
        reader_status, _ = self.http(service, '/handover', handover_body,
                                     key='field-reader-local')
        self.assertEqual(reader_status, 403)
        pub_reader_status, _ = self.http(service, '/publications', deepcopy(self.batch),
                                        key='field-reader-local')
        self.assertEqual(pub_reader_status, 403)

    def test_http_idempotency_key_header_replays(self):
        service = self.start_server()
        keyless = deepcopy(self.batch)
        keyless.pop('idempotency_key', None)
        keyless.pop('batch_id', None)
        keyless['batch'] = {}
        headers = {'Idempotency-Key': 'header-batch-key-001'}
        first_status, first = self.http(service, '/publications', keyless, extra_headers=headers)
        self.assertEqual(first_status, 201)
        retry_status, retry = self.http(service, '/publications', deepcopy(keyless),
                                        extra_headers=headers)
        self.assertEqual(retry_status, 200)
        self.assertEqual(retry, first)
        _, health = self.http(service, '/healthz')
        self.assertEqual(health['cursor'], 2)


if __name__ == '__main__':
    unittest.main()
