# 织品招采澄清检索的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 采购答疑窗口根据投标人追问的织物验收、色差与补遗条款生成附公开补遗文号的投标澄清便笺。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 addendum_editions | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/tenderloom/addendum_editions/contracts.py`  `src/tenderloom/addendum_editions/service.py` | `tests/test_addendum_editions.py` |
| M2 tender_passages | 对疑问承接词展开上文检索词，按局部证据分检索句段 | `POST /answer-tender` | `src/tenderloom/tender_passages/contracts.py` `src/tenderloom/tender_passages/extract.py` `src/tenderloom/tender_passages/service.py` | `tests/test_tender_passages.py` |
| M3 notice_freshness | 按半衰期折算观测信号，近期开场作小幅时效加成 | `POST /answer-tender` | `src/tenderloom/notice_freshness/contracts.py` `src/tenderloom/notice_freshness/freshness.py` `src/tenderloom/notice_freshness/service.py` | `tests/test_notice_freshness.py` |
| M4 disclosure_windows | 匹配现场或公开发放许可的版本与角色，并计算最迟可领时间 | `POST /answer-tender` | `src/tenderloom/disclosure_windows/contracts.py` `src/tenderloom/disclosure_windows/clearance.py` `src/tenderloom/disclosure_windows/service.py` | `tests/test_disclosure_windows.py` |
| M5 addendum_citations | 从现行可见句段提取原文，保留修订号、字符跨度与引用摘要 | `POST /answer-tender` | `src/tenderloom/addendum_citations/contracts.py` `src/tenderloom/addendum_citations/quotes.py` `src/tenderloom/addendum_citations/service.py` | `tests/test_addendum_citations.py` |
| M6 clarification_log | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/tenderloom/clarification_log/contracts.py`  `src/tenderloom/clarification_log/service.py` | `tests/test_clarification_log.py` |
| M7 amendment_chain | 按批次和生效时间解析补遗替换链，保留当前公开条款 | `POST /answer-tender` | `src/tenderloom/amendment_chain/contracts.py` `src/tenderloom/amendment_chain/amendment_chain_rules.py` | `tests/test_amendment_chain.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/tenderloom/disclosure_windows/service.py` | `tests/test_disclosure_windows.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/tenderloom/addendum_editions/service.py` | `tests/test_addendum_editions.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/tenderloom/addendum_editions/service.py` | `tests/test_addendum_editions.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 未来的运营数据不能影响当前请求 | `src/tenderloom/notice_freshness/service.py` | `tests/test_notice_freshness.py::TestSignal::test_future_clock_does_not_enter_decay` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/tenderloom/tender_passages/service.py` | `tests/test_tender_passages.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-45 | 中文引文段落保留原文字符边界 | `src/tenderloom/tender_passages/service.py` | `tests/test_tender_passages.py::TestRetrieval::test_excerpt_has_original_offsets` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/tenderloom/notice_freshness/service.py` | `tests/test_notice_freshness.py::TestSignal::test_candidate_invariance_in_mixed_batch` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/tenderloom/tender_passages/service.py` | `tests/test_tender_passages.py::TestRetrieval::test_upstream_dictionary_replacement` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
