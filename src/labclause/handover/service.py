"""交班对照：把批次裁定与逐条检索/问答回执对齐。"""

from .conflicts import CONFLICT_REASON


def reconcile_search(verdicts: list[dict], search_replies: list[dict]) -> list[dict]:
    """把每条修订在各次检索答复中的引用/冲突/撤销证据对齐到裁定结论。"""
    evidence = []
    for verdict in verdicts:
        observations = []
        cited_in = []
        for index, reply in enumerate(search_replies):
            citations = reply.get('citations', []) if isinstance(reply, dict) else []
            cited_ids = {item.get('id') for item in citations if isinstance(item, dict)}
            conflict = reply.get('conflict') if isinstance(reply, dict) else None
            conflict_ids = {party.get('record_id') for party in (conflict or {}).get('parties', [])}
            blocked_ids = {block.get('record_id') for block in reply.get('revocation_blocks', [])}
            entry = {'query_index': index, 'status': reply.get('status'),
                     'checks': reply.get('checks', [])}
            if verdict.get('record_id') in cited_ids:
                observations.append({**entry, 'role': 'cited'})
                cited_in.append({'query_index': index, 'status': reply.get('status'),
                                 'checks': reply.get('checks', [])})
            elif verdict.get('record_id') in conflict_ids:
                observations.append({**entry, 'role': 'conflict-party'})
            elif verdict.get('record_id') in blocked_ids:
                observations.append({**entry, 'role': 'revocation-blocked'})
        evidence.append({'position': verdict['position'], 'record_id': verdict['record_id'],
                         'book': verdict.get('book', ''), 'procedure': verdict.get('procedure', ''),
                         'verdict': verdict['verdict'], 'is_current': verdict.get('is_current'),
                         'cited_in': cited_in, 'observations': observations})
    return evidence


def compact_search_reply(answer: dict) -> dict:
    conflict = (answer.get('details') or {}).get('conflict')
    blocked = (answer.get('details') or {}).get('blocks')
    return {
        'status': answer.get('status'),
        'reason': answer.get('reason'),
        'checks': answer.get('checks', []),
        'cursor': answer.get('cursor'),
        'receipt': answer.get('receipt'),
        'recall': answer.get('retrieval'),
        'citations': [{'id': item.get('id'), 'section': item.get('section'),
                       'updated': item.get('updated')} for item in answer.get('items', [])],
        'conflict': conflict,
        'revocation_blocks': blocked or [],
    }


def handover_decision_summary(report: dict) -> dict:
    """给交班台的一句话裁定：哪些能按时生效、哪些必须人工。"""
    blocking_conflicts = [c for c in report.get('conflicts', []) if c.get('reason') == CONFLICT_REASON]
    # 未签新稿只会让旧条文继续有效；只有现行要求相互冲突时，问答才不能答复可办。
    return {
        'batch_id': report.get('batch_id'),
        'adjudicated_at': report.get('adjudicated_at'),
        'ready_on_time': report.get('effective_record_ids', []),
        'held_unsigned': report.get('held_unsigned_ids', []),
        'revoked_at_expiry': report.get('revoked_ids', []),
        'conflict_count': len(blocking_conflicts),
        'next_shift_may_accept': not blocking_conflicts,
        'action': 'answer-with-current-procedure' if not blocking_conflicts else 'manual-review',
    }
