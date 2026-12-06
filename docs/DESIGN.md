# 系统设计文档 · 化学试剂俗名查询纠错与危化品词典换版（`lab_cas_query`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 形态：CLI/API（纯后端）
- 核心机制：围绕实验室化学试剂俗名/化学式/CAS 检索纠错与危化品管控词典换版，构建字符级偏移分词、并查集标准 CAS 代表元归约、SQLite WAL 半开时间窗词典发布与回切、稳定 LogSumExp 纯度槽位融合、显式优先级规则裁决与 OOD 温度校准拒识、长度归一防循环束搜索及词典指纹缓存失效、SHA-256 哈希链拦截审计台账。
- 使用者与场景：科研院所与化工企业实验采购检索平台工程师验证俗名纠错召回精度、危化品目录换版实时传播与易制毒禁搜合规拦截。
- **业务对象与输出**：对象：实验室中英文/CAS 检索词与危化品管控词典；结果：归一化 CAS 检索表达式与易制毒禁搜拦截单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 化学式与偏移分词 (`chem_span_parser`) | 识别全角 CAS、上下标化学式、希腊字母与组合字符并校验原文偏移与 CAS 校验位 | `POST /api/parse` | `src/lab_cas_query/chem_span_parser/span_tokenizer.py` `src/lab_cas_query/chem_span_parser/contracts.py` `src/lab_cas_query/chem_span_parser/service.py` | `tests/test_chem_span_parser.py` |
| 俗名等价类归约 (`cas_synonym_cluster`) | 按并查集与确定性代表元规则在激活词典下归并俗名、IUPAC 名与错别字到标准 CAS | `POST /api/clusters/resolve` | `src/lab_cas_query/cas_synonym_cluster/equivalence_merger.py` `src/lab_cas_query/cas_synonym_cluster/contracts.py` `src/lab_cas_query/cas_synonym_cluster/service.py` | `tests/test_cas_synonym_cluster.py` |
| 危化品词典换版 (`hazard_dict_release`) | 校验半开生效时间窗无重叠后发布、激活与回切 SQLite WAL 管控词典 | `POST /api/lexicon/publish` | `src/lab_cas_query/hazard_dict_release/lexicon_release_engine.py` `src/lab_cas_query/hazard_dict_release/contracts.py` `src/lab_cas_query/hazard_dict_release/service.py` | `tests/test_hazard_dict_release.py` |
| 纯度槽位置信融合 (`purity_slot_binder`) | 提取等级、纯度、浓度、包装槽位并以稳定 LogSumExp 融合极端 Logits | `POST /api/purity/bind` | `src/lab_cas_query/purity_slot_binder/slot_logsumexp_binder.py` `src/lab_cas_query/purity_slot_binder/contracts.py` `src/lab_cas_query/purity_slot_binder/service.py` | `tests/test_purity_slot_binder.py` |
| 易制毒管控与 OOD 拒识 (`restricted_term_blocker`) | 执行多规则显式优先级裁决输出冲突报告，并基于温度缩放与自由能拒识 OOD 别名 | `POST /api/blocker/evaluate` | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py` `src/lab_cas_query/restricted_term_blocker/contracts.py` `src/lab_cas_query/restricted_term_blocker/service.py` | `tests/test_restricted_term_blocker.py` |
| 束搜索表达式改写 (`formula_query_builder`) | 构造防重复循环的归一化 CAS 布尔检索表达式并随词典指纹变更自动失效旧缓存 | `POST /api/query/rewrite` | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py` `src/lab_cas_query/formula_query_builder/contracts.py` `src/lab_cas_query/formula_query_builder/service.py` | `tests/test_formula_query_builder.py` |
| 改写与拦截审计台账 (`chemical_rewrite_ledger`) | 在 SQLite WAL 持久化哈希链改写台账与易制毒禁搜拦截单，支持校验与原子导出 | `GET /api/audit/summary` | `src/lab_cas_query/chemical_rewrite_ledger/audit_ledger_store.py` `src/lab_cas_query/chemical_rewrite_ledger/contracts.py` `src/lab_cas_query/chemical_rewrite_ledger/service.py` | `tests/test_chemical_rewrite_ledger.py` |
| 词典撤销与拦截单去向裁定 (`chemical_rewrite_ledger`) | 撤销误列词典并按可核实拦截依据与复核状态逐单裁定历史拦截单放行/挂起，撤销单号幂等写入变更流水 | `POST /api/lexicon/revoke` `POST /api/audit/tickets/review` `GET /api/lexicon/revocations` | `src/lab_cas_query/chemical_rewrite_ledger/lexicon_revocation_store.py` `src/lab_cas_query/chemical_rewrite_ledger/revocation_adjudicator.py` | `tests/test_lexicon_revocation.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 同一危化品（如高锰酸钾、氰化钾、三氯甲烷）同时命中多条管控或豁免规则；直觉处理易导致：按规则表书写顺序先到先得或后者覆盖，调整顺序即改变放行/拦截结果 | 按显式全序 `(-action_rank, -priority, rule_id)` 裁决并生成 `RuleConflictReport` 冲突明细 | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py:47` | `tests/test_restricted_term_blocker.py::TestRestrictedTermBlocker::test_rule_order_permutations_produce_identical_verdict_and_conflict_report` |
| 实体等价类归并一致性 | 化学俗名、IUPAC 名、商品代号与历史误录 CAS 多边归并；直觉处理易导致：字典直接覆盖或按输入顺序选代表元，打乱输入后标准 CAS 漂移 | 路径压缩并查集归并连通分量，按官方词典在册性、CAS 校验位与数值三元组全序选举代表元 | `src/lab_cas_query/cas_synonym_cluster/equivalence_merger.py:86` | `tests/test_cas_synonym_cluster.py::TestCasSynonymCluster::test_shuffled_alias_edges_yield_identical_clusters_and_representative` |
| 版本生效时间窗重叠控制 | 紧急补丁词典生效时间窗与现有目录重叠或边界归属模糊；直觉处理易导致：两版目录同时生效或换版边界时刻取到随机版本 | 强制 UTC 半开区间 `[effective_from, effective_until)` 重叠检测，拒绝冲突发布并允许端点连续相接 | `src/lab_cas_query/hazard_dict_release/lexicon_release_engine.py:55` | `tests/test_hazard_dict_release.py::TestHazardDictRelease::test_overlapping_effective_window_rejected_with_conflict_details` |
| 极端得分数值溢出稳定性 | 槽位绑定或召回打分出现 `±500` 极端 Logits；直觉处理易导致：直接 `math.exp(x)` 触发上溢 `OverflowError`/`inf` 或下溢 `0/0` 得 `NaN` | 减去局部最大值 `max(x)` 计算稳定 LogSumExp 与 Softmax，并与 50 位 Decimal 基线误差对账 `< 1e-6` | `src/lab_cas_query/purity_slot_binder/slot_logsumexp_binder.py:55` | `tests/test_purity_slot_binder.py::TestPuritySlotBinder::test_extreme_positive_and_negative_logits_stability` |
| 置信度校准与分布外拒识 | 未校准过自信 Logits 盲目放行未知分布外化学别名；直觉处理易导致：Softmax 输出 0.99 虚假高置信，未知伪化合物绕过审核进入检索 | 网格拟合温度缩放显著降低 ECE，联合自由能分数与词典相似度显式输出 `OOD_REJECTED` 拒识 | `src/lab_cas_query/restricted_term_blocker/precursor_rule_arbiter.py:167` | `tests/test_restricted_term_blocker.py::TestRestrictedTermBlocker::test_temperature_scaling_reduces_ece_on_overconfident_logits` |
| 多字节混排与偏移映射保真 | 全角 CAS、化学上下标、希腊字母与组合音调符混排；直觉处理易导致：先做 NFKC/小写折叠再正则切词，导致回切原文 `[start, end)` 字符偏移错位 | 构建逐字符 `(raw_start, raw_end)` 投影表并聚合组合变音簇，确保每个 Span 原文切片逐字吻合 | `src/lab_cas_query/chem_span_parser/span_tokenizer.py:64` | `tests/test_chem_span_parser.py::TestChemSpanParser::test_fullwidth_cas_and_subscript_exact_raw_offsets` |
| 束搜索预算与合法序列约束 | 束搜索偏好极短残缺改写、陷入重复子句循环或输出 `O -> I-PURITY` 非法 BIO 序列；直觉处理易导致：贪心/无惩罚解码截断槽位、重复拼接同子句或产出非法标签转移 | Wu 长度归一化 + n-gram 重复阻断束搜索 + Viterbi 硬转移掩码，保证零非法 BIO 转移 | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py:180` | `tests/test_formula_query_builder.py::TestFormulaQueryBuilder::test_beam_search_blocks_repetition_and_avoids_short_truncation` |
| 版本与参数变更缓存自动失效 | 危化品词典换版或策略参数调整后仍静默复用旧改写缓存，或阶段图含环；直觉处理易导致：换版为 `v2` 后仍返回 `v1` 放行表达式导致易制毒漏拦 | 阶段依赖图 DFS 环检测 + 绑定 `(lexicon_version, lexicon_digest, policy_digest)` 的缓存键并在摘要变更时自动清空陈旧项 | `src/lab_cas_query/formula_query_builder/beam_rewrite_engine.py:268` | `tests/test_formula_query_builder.py::TestFormulaQueryBuilder::test_lexicon_digest_change_invalidates_stale_rewrite_cache` |

## 4. 核心不变式与一致性约束

- **字符偏移不变量**：任意中英/全角/上下标/组合字符混排输入，所有产出 `ChemSpan` 均满足 `raw_query[raw_start:raw_end] == raw_text`。
- **数值精度不变量**：极端 `±500` Logits 下稳定 `LogSumExp` 与 50 位 `Decimal` 基线绝对误差 `< 1e-6`，概率和恒等于 `1.0`。
- **换版传播不变量**：`hazard_dict_release` 切换或回切生效词典后，下游 `cas_synonym_cluster`、`restricted_term_blocker`、`formula_query_builder`（缓存自动失效）与 `chemical_rewrite_ledger` 立即一致生效新版本指纹。
- **审计链完整性不变量**：`chemical_rewrite_ledger` 每条记录的 `entry_hash` 依赖前驱 `prev_hash` 与词典摘要，任意单行篡改均被 `verify_integrity_chain()` 检出。

## 5. 运行边界与非目标范围

- 当前版本聚焦文本检索词解析、词典版本控制与结构化 CAS 表达式改写，不包含 SMILES/InChI 二维分子图子结构同构搜索与真实供应商库存下单接口。
