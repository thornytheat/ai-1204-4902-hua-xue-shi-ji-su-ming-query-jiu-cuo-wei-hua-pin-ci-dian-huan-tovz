# 架构与核心设计 · 化学试剂俗名查询纠错与危化品词典换版服务 (`lab_cas_query`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：围绕实验室化学试剂俗名/化学式/CAS 检索纠错与危化品管控词典换版，构建字符级偏移分词、并查集标准 CAS 代表元归约、SQLite WAL 半开时间窗词典发布与回切、稳定 LogSumExp 纯度槽位融合、显式优先级规则裁决与 OOD 温度校准拒识、长度归一防循环束搜索及词典指纹缓存失效、SHA-256 哈希链拦截审计台账。
- **业务场景**：科研院所与化工企业实验采购检索平台工程师验证俗名纠错召回精度、危化品目录换版实时传播与易制毒禁搜合规拦截。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 化学式与偏移分词 (`chem_span_parser`) | 识别全角 CAS、上下标化学式、希腊字母与组合字符并校验原文偏移与 CAS 校验位 | `src/lab_cas_query/chem_span_parser/span_tokenizer.py` `src/lab_cas_query/chem_span_parser/contracts.py` `src/lab_cas_query/chem_span_parser/service.py` | `tests/test_chem_span_parser.py` |
| 俗名等价类归约 (`cas_synonym_cluster`) | 按并查集与确定性代表元规则在激活词典下归并俗名、IUPAC 名与错别字到标准 CAS | `src/lab_cas_query/cas_synonym_cluster/equivalence_merger.py` `src/lab_cas_query/cas_synonym_cluster/contracts.py` `src/lab_cas_query/cas_synonym_cluster/service.py` | `tests/test_cas_synonym_cluster.py` |
| 危化品词典换版 (`hazard_dict_release`) | 校验半开生效时间窗无重叠后发布、激活与回切 SQLite WAL 管控词典 | `src/lab_cas_query/hazard_dict_release/lexicon_release_engine.py` `src/lab_cas_query/hazard_dict_release/contracts.py` `src/lab_cas_query/hazard_dict_release/service.py` | `tests/test_hazard_dict_release.py` |
| 纯度槽位置信融合 (`purity_slot_binder`) | 提取等级、纯度、浓度、包装槽位并以稳定 LogSumExp 融合极端 Logits | `src/lab_cas_query/purity_slot_binder/slot_logsumexp_binder.py` `src/lab_cas_query/purity_slot_binder/contracts.py` `src/lab_cas_query/purity_slot_binder/service.py` | `tests/test_purity_slot_binder.py` |
| 易制毒管控与 OOD 拒识 (`restricted_term_blocker`) | 执行多规则显式优先级裁决输出冲突报告，并基于温度缩放与自由能拒识 OOD 别名 | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py` `src/lab_cas_query/restricted_term_blocker/contracts.py` `src/lab_cas_query/restricted_term_blocker/service.py` | `tests/test_restricted_term_blocker.py` |
| 束搜索表达式改写 (`formula_query_builder`) | 构造防重复循环的归一化 CAS 布尔检索表达式并随词典指纹变更自动失效旧缓存 | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py` `src/lab_cas_query/formula_query_builder/contracts.py` `src/lab_cas_query/formula_query_builder/service.py` | `tests/test_formula_query_builder.py` |
| 改写与拦截审计台账 (`chemical_rewrite_ledger`) | 在 SQLite WAL 持久化哈希链改写台账与易制毒禁搜拦截单，支持校验与原子导出 | `src/lab_cas_query/chemical_rewrite_ledger/audit_ledger_store.py` `src/lab_cas_query/chemical_rewrite_ledger/contracts.py` `src/lab_cas_query/chemical_rewrite_ledger/service.py` | `tests/test_chemical_rewrite_ledger.py` |
| 词典撤销与拦截单去向裁定 (`chemical_rewrite_ledger`) | 撤销误列词典并逐单裁定历史拦截单放行/挂起，回执落变更流水且撤销单号幂等 | `src/lab_cas_query/chemical_rewrite_ledger/lexicon_revocation_store.py` `src/lab_cas_query/chemical_rewrite_ledger/revocation_adjudicator.py` | `tests/test_lexicon_revocation.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同一危化品（如高锰酸钾、氰化钾、三氯甲烷）同时命中多条管控或豁免规则：按显式全序 `(-action_rank, -priority, rule_id)` 裁决并生成 `RuleConflictReport` 冲突明细 | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py:47` | `tests/test_restricted_term_blocker.py::TestRestrictedTermBlocker::test_rule_order_permutations_produce_identical_verdict_and_conflict_report` |
| INV-02 | 化学俗名、IUPAC 名、商品代号与历史误录 CAS 多边归并：路径压缩并查集归并连通分量，按官方词典在册性、CAS 校验位与数值三元组全序选举代表元 | `src/lab_cas_query/cas_synonym_cluster/equivalence_merger.py:86` | `tests/test_cas_synonym_cluster.py::TestCasSynonymCluster::test_shuffled_alias_edges_yield_identical_clusters_and_representative` |
| INV-03 | 紧急补丁词典生效时间窗与现有目录重叠或边界归属模糊：强制 UTC 半开区间 `[effective_from, effective_until)` 重叠检测，拒绝冲突发布并允许端点连续相接 | `src/lab_cas_query/hazard_dict_release/lexicon_release_engine.py:55` | `tests/test_hazard_dict_release.py::TestHazardDictRelease::test_overlapping_effective_window_rejected_with_conflict_details` |
| INV-04 | 槽位绑定或召回打分出现 `±500` 极端 Logits：减去局部最大值 `max(x)` 计算稳定 LogSumExp 与 Softmax，并与 50 位 Decimal 基线误差对账 `< 1e-6` | `src/lab_cas_query/purity_slot_binder/slot_logsumexp_binder.py:55` | `tests/test_purity_slot_binder.py::TestPuritySlotBinder::test_extreme_positive_and_negative_logits_stability` |
| INV-05 | 未校准过自信 Logits 盲目放行未知分布外化学别名：网格拟合温度缩放显著降低 ECE，联合自由能分数与词典相似度显式输出 `OOD_REJECTED` 拒识 | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py:167` | `tests/test_restricted_term_blocker.py::TestRestrictedTermBlocker::test_temperature_scaling_reduces_ece_on_overconfident_logits` |
| INV-06 | 全角 CAS、化学上下标、希腊字母与组合音调符混排：构建逐字符 `(raw_start, raw_end)` 投影表并聚合组合变音簇，确保每个 Span 原文切片逐字吻合 | `src/lab_cas_query/chem_span_parser/span_tokenizer.py:64` | `tests/test_chem_span_parser.py::TestChemSpanParser::test_fullwidth_cas_and_subscript_exact_raw_offsets` |
| INV-07 | 束搜索偏好极短残缺改写、陷入重复子句循环或输出 `O -> I-PURITY` 非法 BIO 序列：Wu 长度归一化 + n-gram 重复阻断束搜索 + Viterbi 硬转移掩码，保证零非法 BIO 转移 | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py:180` | `tests/test_formula_query_builder.py::TestFormulaQueryBuilder::test_beam_search_blocks_repetition_and_avoids_short_truncation` |
| INV-08 | 危化品词典换版或策略参数调整后仍静默复用旧改写缓存，或阶段图含环：阶段依赖图 DFS 环检测 + 绑定 `(lexicon_version, lexicon_digest, policy_digest)` 的缓存键并在摘要变更时自动清空陈旧项 | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py:268` | `tests/test_formula_query_builder.py::TestFormulaQueryBuilder::test_lexicon_digest_change_invalidates_stale_rewrite_cache` |
| INV-09 | 错版词典撤销后历史拦截单整批放行或全部挂起：按「现行词典可核实禁搜依据 + 拦截单复核状态」逐单裁定放行/挂起；已撤销版本禁止再激活/再发布/回切，切版失败保留上一版，撤销单号幂等不重复写入变更流水 | `src/lab_cas_query/chemical_rewrite_ledger/revocation_adjudicator.py:31` | `tests/test_lexicon_revocation.py::TestLexiconRevocation::test_consecutive_rollbacks_never_return_to_revoked_version` |
