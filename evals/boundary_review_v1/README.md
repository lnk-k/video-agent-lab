# 人工边界复核 v1

当前状态：PENDING_HUMAN_REVIEW。四个方案、八段原声，所有人工评分为空。review.md 固定评分口径；annotations.json 是待填表，不是已完成标注。组别映射保存在本机 data/reviews/boundary-human-v1/mapping.json，评分前不展示。

已有开发案例且用户看过历史结果，因此隐藏组别并非严格盲评；此数据不作为独立测试集。后续依据用户实际听音反馈填写，保留评审者、时间与原声证据点。未反馈项保持 null。

生成命令：`.venv/bin/python scripts/prepare_boundary_review.py --output data/reviews/NEW_NAME`。输出目录不可已存在，避免覆盖评分。
