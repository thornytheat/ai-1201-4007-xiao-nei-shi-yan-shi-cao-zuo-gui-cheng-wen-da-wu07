from ..domain import InputError
from .contracts import RankTuning, Selection
from .ordering import choose, decision_metrics


def _base_rank(query, offers, source, frame):
    if frame.manual_release != source.manual_release:
        raise InputError('cannot rank records from a different release')
    policy = frame.data.get('config',{}).get('ranking',{})
    if not isinstance(policy,dict):
        raise InputError('ranking policy must be an object')
    limits = RankTuning.parse(policy)
    if not offers:
        return Selection.absent('no-eligible-retrieval')
    credible = tuple(offer for offer in offers if limits.minimum <= offer.score)
    if not credible:
        return Selection.absent('below-retrieval-floor',evaluated=len(offers))
    ranked = choose(query,credible,source,limits,policy)
    quality = decision_metrics(query,ranked,limits)
    return Selection(ranked.cited_sections,{**ranked.answer_evidence,'metrics':quality},ranked.cause)


def score_intervals(selected):
    data = sorted(offer.score for offer in selected.cited_sections)
    if data:
        lowest, highest = data[0], data[-1]
        return dict(low=round(lowest,6),high=round(highest,6),gap=round(highest-lowest,6),
                    ties=len(data)-len({round(x,9) for x in data}))
    return dict(low=None,high=None,gap=None,ties=0)


def explain_order(offered, selected, limit):
    old = {entry.record.key:idx for idx,entry in enumerate(offered,1)}
    picked = {item.record.key:idx for idx,item in enumerate(selected.cited_sections,1)}
    if picked.keys()-old.keys():
        raise InputError('candidate missing retrieval provenance')
    serialized = [dict({'evidence':item.excerpt_proof},id=item.record.key,label=item.record.label,routes=item.recall_channels,
                       group=item.record.group,score=round(item.score,6),position=position)
                  for position,item in enumerate(selected.cited_sections[:limit],1)]
    changes = [dict(key=key,**{'from':old[key],'to':new}) for key,new in picked.items() if old[key]!=new]
    dropped = [key for key in old if key not in picked]
    return dict({'evidence':selected.answer_evidence},results=serialized,selected=len(picked),cause=selected.cause,
                revision_to_order={'moved':changes,'removed':dropped},score_band=score_intervals(selected),
                recall_to_selection=len(picked)/len(old) if old else 0,
                funnel={'candidates':len(old),'selected':len(picked),'dropped':len(dropped)})


def select_position(selected, key):
    inverse = {item.record.key:step for step,item in enumerate(selected.cited_sections,1)}
    return inverse.get(key)


from .ordering import final_policy


def rank(query, offers, source, frame):
    raw_choice = _base_rank(query,offers,source,frame)
    return final_policy(query,raw_choice)
