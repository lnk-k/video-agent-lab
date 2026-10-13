# 本目录结果的作废说明

本目录是第一轮运行的原始输出，**其数字不作为结论依据**，保留仅为可追溯。

作废原因（两项，均已修复）：

1. **标签索引错误**：第一版 `dataset.json` 手工挑选检索段时序号漂移，`d01/d07/t01/t03/t06/t07/t09/t16/t17/t18/t19/t24` 共 12 条查询的 `relevant_ids` 指向无关片段。修复方式见 `evals/multisource_v1/dataset.json` 的 `label_revision`。
2. **排序实现**：本目录使用词元-only 的关键词排序。此后 `src/video_agent/search.py` 增加了二字组覆盖率与 20% 覆盖率下限（见 `docs/多素材检索评测第一轮.md`）。

当前有效结果：`../multisource_v1_frozen_20261013b/`（修正标签、旧排序，仅作对比）与
`../multisource_v1_frozen_20261013_ranker2/`（修正标签 + 本轮排序，**建议引用**）。
