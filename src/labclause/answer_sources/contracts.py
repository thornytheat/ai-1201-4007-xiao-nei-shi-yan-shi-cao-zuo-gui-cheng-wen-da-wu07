from dataclasses import dataclass, field
from math import exp
from typing import NamedTuple
from ..domain import integer, number


@dataclass(frozen=True)
class Selection:
    cited_sections: tuple
    answer_evidence: dict = field(default_factory=dict)
    cause: str = ''

    @classmethod
    def absent(cls, cause, **contextual):
        return cls(cited_sections=(),answer_evidence=contextual,cause=cause)


def sigmoid(logit):
    bounded = exp(-abs(logit))
    magnitude = bounded/(1+bounded)
    return 1-magnitude if logit>=0 else magnitude


def freshness(card, at, horizon):
    return min(horizon,max(0,horizon-(at-card.updated)))/horizon


class RankTuning(NamedTuple):
    minimum: float
    horizon: int
    diversity: int

    @classmethod
    def parse(cls, requested):
        val = requested.get
        return cls(number(val('minimum_score',0),'ordered scoring floor',0,1000),
                   integer(val('fresh_seconds',86400),'file freshness window',1,8640000),
                   integer(val('group_cap',2),'maximum per group',1,20))

    def values(self, candidate, requested):
        factor = freshness(candidate.record,requested.at,self.horizon)
        return candidate.score,factor
