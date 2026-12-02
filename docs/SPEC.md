# 织品招采澄清检索接口契约

## 请求与状态

`at`、`starts`、`ends` 使用同一时钟的整数秒，区间包含开始、不包含结束。`region` 与 `roles` 由运营入口提供。`actor` 表示业务主体，`request_id` 是一次决定的幂等键，在同一个激活代际内必须绑定相同请求体。

`records[]` 是登记的完整修订，含 `key`、`revision`、`title`、`body`、有效区间、敏感角色、展示分组、标签、分面和业务属性。删除写入 `remove[]`，元素只需业务键和新修订号。发版、回滚和实时冻结均比较 `expected_epoch`。固定 `version` 标识内容版本，`epoch` 则在激活内容版本或实时冻结变化时前进。

## 决策

- 匹配现场或公开发放许可的版本与角色，并计算最迟可领时间。
- 对疑问承接词展开上文检索词，按局部证据分检索句段。
- 按半衰期折算观测信号，近期开场作小幅时效加成。在线得分是候选相关性与信号权重之积。`signals.origins` 声明各信号来源及退化原因计数。
- 按批次和生效时间解析补遗替换链，保留当前公开条款。通过的条目在 `operator_check` 证据中附带该场景的计算结果。
- 从现行可见句段提取原文，保留修订号、字符跨度与引用摘要。候选分数必须有限，`selection_metrics` 来自当前可见集合及最终展示条目。

## 返回状态

- `ready` 返回可执行的条目，`no_match` 返回空列表和解释字段。
- 发布回执中的 `rejected` 标识未进入状态的坏行，歧义变更与陈旧输入分别返回 422 与 409。
- 不可见的条目由后台在召回前排除。实时冻结在回滚时继续生效。已提交的决定可以通过原来相同条件重试，当前登记代际变化后使用新状态重新求值。

## 反馈驱动的定向收紧

`followup` 结果按 `(epoch, run)` 关联回执，`POST /outcomes` 只接受每个决定一条结果（同事件名重发幂等，冲突结果返回 409）。当班可以用 `tighten` 子命令或 `POST /tightening`（`/tighten`、`/feedback` 为别名）依据**当前激活代际**窗内误答产出定向收紧决定：

- 入参 `at` 为统计截点（缺省取窗内最新反馈时间），`window_seconds` 为统计窗（默认 1800，半开区间 `[at-window, at)`）；`min_samples`、`min_failures`、`min_error_rate`、`min_failure_share` 是“误答集中”的判定门槛；`reliable_min_passage`、`reliable_min_terms` 是收紧追问下的可靠支撑门槛。
- 反馈归属取自决定落库时写入的 `attribution`（规范追问键、`facets.topic`、候选条款的 `question_contract`）与答复 `citations/items` 的条款键。
- 只有窗内样本数、失败数、目标自身错误率、占窗内失败份额同时达标 的追问与条款才进入 `questions` / `clauses` 名单；样本稀疏的目标进 `not_triggered` 并带 `SPARSE_SAMPLE` 等原因；滑出窗口的旧失败只进 `stale`（`OUTSIDE_STATISTICAL_WINDOW`），不触发收紧。
- 决定以带锁原子 JSON 保存在状态目录 `tightening.json`（按 epoch 一份），重启不丢；`{"action":"status"}` 查当前决定，`{"action":"release"}` 解除。`GET /tightening` 返回当前代际决定，`GET /activity` 也附带 `tightening`。
- 执行只作用于决定之后的**新请求**：命中收紧追问时，句段必须同时达到可靠门槛才允许引文，弱句段计入 `omitted_support.TIGHTENED_SUPPORT` 与答复 `tightening` 报告；该追问下无可靠支撑时返回 `no_match` 且 `citations=[]`、`answer=""`，不给无依据引文；名单外、支撑达标的正常条款照常引用。被点名的缺支撑条款在本代际进入候选前定向隔离，计数在 `filtered.TIGHTENED_CLAUSE_QUARANTINE` 与 `tightening_quarantine` 中可见；其余长尾条款与未命中追问保持原宽松口径。
- 同一 `request_id`（同代际、同请求体哈希）的重试仍回放已封存原答，不新增回执、不受收紧决定影响；代际切换后旧决定不再生效，新请求按当前登记与决定重新求值。

班次重放见 `scripts/feedback_shift.py` 与 `sample_data/feedback_shift/`（`register.json` 场景、`tighten.json` 判定参数），断言集中触发、稀疏/旧失败不触发、收紧后无依据引文消失、健康条款可用、重试沿用原答与解除恢复。

## 本地样本

`register.json` 初始化在班记录以及策略，`request.json` 重放投标人追问的织物验收、色差与补遗条款，`late_changes.json` 同时携带修订、撤回和期限上下界颠倒的坏行。`hold.json` 适合交接时临时冻结备用项。`sample_data/feedback_shift/` 是反馈定向收紧的班次重放场景。
