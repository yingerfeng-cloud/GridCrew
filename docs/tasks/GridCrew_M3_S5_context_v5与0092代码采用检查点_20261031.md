# M3 S5 context v5 与0092代码采用检查点

日期：2026-10-31。状态：代码已采用并提交`3ae44fd`，源码`736dde093a9f64dfd4159b7ead97c15a732546b310d97af284925a05fea2c635`。S5未完成。

原库已单次采用0092，全部141表／13资金派发表／unknown、函数OID与权限／其他正文／trigger及原7资源严格保持；API、三Worker及本批来源均停止，native RUNNING=0。本轮新源码尚未发送真实模型请求，旧调用、失败、unknown和175项pending保持。

- Gov2保留完整自治限额；context v5仅可逆编码Schema及重复引用元数据，输出契约、业务来源和8000上限不变。旧治理及context v1–4仍按原marker重建。
- 0092只在Suite通用allowlist及V3精确门禁两处接纳新实现pin，保留旧ae09；Dataset／CaseInput的0091约束不变，不改Oracle或阈值。
- 新scorer为`7a9fca9337d6e2d045c568bba04c44f8d6feb22dd73cfb78149c0c3431c749f8`，observer为`db266d3af2d47546bae608b34512f7a517404d6a83f1f0e38bbc6743d578c456`。
- 隔离定向165项、旧编码／golden199项、迁移软件22项及独立复核27项通过；B此前11项PG仅collected；Root随后独立PG实跑897项（1项空库／M2升级＋896项集成）全部通过，0失败／skip／unexpected，本次资源已清理、既有资源保持。
- C用实际四候选／Dataset2／240 Goal及12份先验重建全部输入；默认composer逐字及两提供方wire SHA与独立编码一致，240项均不超过8000，最坏7797／7780。这是离线容量证明，不是模型或720评测通过。
- Root合并检查20文件mypy／Ruff／format通过；软件首轮215通过、4项旧V7/V8正向历史测试失败。只补测试时钟覆盖，生产未变；首轮补时钟仍失败的日志保留，最终4通过／85 deselected，第20个测试文件单独核验通过。

原件见[机器记录](evidence/m3_context_v5_code_adoption_20261031.json)及`.tools/m3-context-v5-root-20261031`；失败日志不覆盖。

下一步固定新源码和runtime，再在同一正式Run的180项中依次窄选N04／S10／S09验证；通过后继续其余177项。不新建Sandbox，不重建四候选、80份Artifact、240 Goal或12份先验，不恢复旧Run。
