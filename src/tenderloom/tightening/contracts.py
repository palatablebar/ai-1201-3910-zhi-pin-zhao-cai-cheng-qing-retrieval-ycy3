from dataclasses import dataclass, field
from typing import Mapping

from ..model import ContractError, integer, mapping, number


PLAN_SCHEMA = 'tenderloom-tightening/v1'


@dataclass(frozen=True)
class TighteningRules:
    """收紧判定与执行门槛。

    统计纪律（与 clarification_log.rolling_funnel 一样使用半开区间
    ``[at-window, at)``）：

    * ``window_seconds``：反馈统计窗长度；滑出窗口的旧失败不参与判定；
    * ``min_samples``：目标在窗内的最小观测数，低于它属于样本稀疏；
    * ``min_failures`` / ``min_error_rate`` / ``min_failure_share``：
      “误答集中”的三重条件——失败次数、目标自身错误率、占窗内全部失败的份额；
    * ``reliable_min_passage`` / ``reliable_min_terms``：被收紧追问下，
      句段必须达到的可靠支撑门槛（高于检索/引文的宽松默认值）。
    """

    window_seconds: int = 1800
    min_samples: int = 3
    min_failures: int = 2
    min_error_rate: float = 0.5
    min_failure_share: float = 0.5
    reliable_min_passage: float = 0.3
    reliable_min_terms: int = 2

    @classmethod
    def parse(cls, payload):
        params = mapping(payload, 'tightening request')
        return cls(
            window_seconds=integer(params.get('window_seconds', 1800), 'window_seconds', 60, 604800),
            min_samples=integer(params.get('min_samples', 3), 'min_samples', 1, 100000),
            min_failures=integer(params.get('min_failures', 2), 'min_failures', 1, 100000),
            min_error_rate=number(params.get('min_error_rate', 0.5), 'min_error_rate', 0.0, 1.0),
            min_failure_share=number(params.get('min_failure_share', 0.5), 'min_failure_share', 0.0, 1.0),
            reliable_min_passage=number(params.get('reliable_min_passage', 0.3),
                                        'reliable_min_passage', 0.0, 1.0),
            reliable_min_terms=integer(params.get('reliable_min_terms', 2),
                                       'reliable_min_terms', 0, 50),
        )

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ContractError('tightening rules: OBJECT_REQUIRED')
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})

    def as_dict(self):
        return {key: getattr(self, key) for key in self.__dataclass_fields__}


@dataclass(frozen=True)
class SupportGate:
    """单次请求的追问支撑门槛。

    ``question_targets`` 非空表示当前请求命中了被收紧的追问；此时所有候选
    句段都要通过可靠支撑门槛。``clause_keys`` 是被点名隔离的缺支撑条款
    （隔离在进入选择前完成，这里只负责句段级判定）。
    """

    active: bool
    scope: Mapping = field(default_factory=dict)
    question_targets: tuple = ()
    clause_keys: frozenset = frozenset()
    min_passage: float = 0.0
    min_terms: int = 0

    @classmethod
    def inactive(cls, scope):
        return cls(False, dict(scope or {}))

    @property
    def question_gated(self):
        return bool(self.question_targets)

    def applies_to(self, document_key):
        return self.active and (self.question_gated or document_key in self.clause_keys)

    def allows(self, piece, document_key):
        if not self.active or not self.applies_to(document_key):
            return True
        match = piece.get('match', 0) if isinstance(piece, dict) else 0
        terms = piece.get('matched_terms', 0) if isinstance(piece, dict) else 0
        return match >= self.min_passage and terms >= self.min_terms

    def report(self, stats=None):
        report = {
            'active': self.active,
            'scope': dict(self.scope or {}),
            'question_targets': [target.get('key') for target in self.question_targets],
            'clause_targets': sorted(self.clause_keys),
            'bar': ({'min_passage': self.min_passage, 'min_terms': self.min_terms}
                    if self.active and self.question_gated else None),
        }
        if stats:
            report.update(stats)
        return report
