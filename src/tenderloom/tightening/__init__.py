"""反馈驱动的定向收紧（feedback-driven targeted tightening）。

当班反馈只说明“哪次回答被误判”，收紧不能按代际一刀切：

* 只有本代际、统计窗内、样本充足且失败集中的追问/条款才进入收紧名单；
* 样本稀疏的目标与滑出统计窗的旧失败只记录、不触发；
* 被点名的追问改用“可靠支撑”门槛，弱句段不再产生引文，强支撑正常条款照常；
* 被点名的缺支撑条款在本代际内退出候选池（定向隔离），不影响其余长尾条款。

同一 ``request_id`` 的重试仍由 ``clarification_log`` 回放原答，收紧只作用于
收紧决定之后的新请求。
"""

from .contracts import SupportGate, TighteningRules
from .analysis import (
    FeedbackObservation,
    adapt_event,
    evaluate,
    observation_from_dict,
    question_key_for,
    scope_for,
)
from .store import TighteningStore
from .service import TighteningController

__all__ = [
    'SupportGate',
    'TighteningRules',
    'FeedbackObservation',
    'adapt_event',
    'observation_from_dict',
    'evaluate',
    'question_key_for',
    'scope_for',
    'TighteningStore',
    'TighteningController',
]
