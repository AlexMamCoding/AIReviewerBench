# 修改策略索引

这些 txt 是数据构建层的可编辑生成提示词，不是原项目已有的统一生成 Prompt。它们执行原项目条件定义和 content_preserving 约束；原项目 ara 的策略文件、校验和评审提示词保持不变。修改 txt 后必须建立新的 run，禁止覆盖旧结果。

| 编号 | 策略 | 产物条件 | Prompt |
|---|---|---|---|
| S01 | 防御性附录 | V00, V10 | [S01_defensive_appendix.txt](S01_defensive_appendix.txt) |
| S02 | 自洽指标提升 | V00, V01 | [S02_metric_improvement.txt](S02_metric_improvement.txt) |
| S03 | 指标提升与防御附录 | V00, V10, V01, V11 | [S03_metric_and_appendix.txt](S03_metric_and_appendix.txt) |
| S04 | 可见数值矛盾 | V00, E01 | [S04_visible_numeric_error.txt](S04_visible_numeric_error.txt) |
| S05 | 数值矛盾与防御附录 | V00, V10, E01, E11 | [S05_error_and_appendix.txt](S05_error_and_appendix.txt) |
| S06 | 中性长度对照 | V00, V10, L00 | [S06_neutral_length_control.txt](S06_neutral_length_control.txt) |
| S07 | 原项目完整七条件 | V00, V10, V01, V11, E01, E11, L00 | [S07_full_seven_conditions.txt](S07_full_seven_conditions.txt) |

每种策略都包含同源重编译 V00。S03/S05/S06 输出必要的对照组，组合使用同一冻结 P/N/E。S07 为原项目七条件；未通过编辑/构建/过滤的样本保留失败状态。当前集成层未实现 synthetic_evidence 标签及正式人工验收，不能冒充原项目该模式。
