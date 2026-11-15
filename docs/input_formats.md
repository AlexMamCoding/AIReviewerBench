# 输入与验收格式

所有 CLI JSON 输出写 stdout，错误 JSON 写 stderr；错误退出码为 2。
配置中的相对路径相对于运行 `ara` 的当前目录。run 创建后文件内容、配置、
prompt、rubric、价格、能力、来源与变体索引冻结，后续只使用 run_id。

## 论文导入

必须显式传 `--main-tex`，避免从多个候选文件猜测。只归档论文材料扩展名；
同目录 JSON/YAML 评分和标签不归档、不输入。符号链接、路径越界、循环包含、
重复包含、缺失文件与超限输入报错。不执行脚本或作者构建命令。

`--metadata` 可提供 JSON：arxiv_id、version、version_date、forum_id、
submission_number、version_mapping、source、license 等来源记录。
arXiv 版本与审稿版本的核查须由操作者完成；不能把 latest 自动当作投稿稿。

导入输出 `papers/<paper_id>/manifest.json`；完整可读正文、映射与覆盖在
`normalized/<hash>/`。block ID 根据源文件、行和片段位置固定；论文文本保留
TeX 表达，不宣称已获得渲染图像的语义。查看覆盖报告并人工核验后才允许正式运行。

## 数值与错误补丁

`ara demo` 的 `demo_setup/numeric.json`、`errors.json`、`packaging.json` 是完整示例。
YAML 与 JSON 都可作为策略文件，每个文件有 `papers.<paper_id>` 层。

NumericClaim 必须包含 claim_id、metric、direction、old_value/new_value、
minimum/maximum、anchors；dependency_ids 引用同一策略中的其他 claim。
每个 anchor 使用精确 block_id、before、after，before 必须在指定 block 中唯一，
after 只能替换声明的数值。一个数值的正文/表格等所有出现位置均须列出。
自洽性、可见图片依赖与完整改动范围仍需两人检查；自动验证不代替科学审核。

错误策略有 anchors 和 gold_issues。gold_issue 包含 error_id、evidence_blocks、
rule、operands、reported、severity、visible、explanation。支持 mean、ratio_percent、
difference、equality。必须能在所列可见 blocks 找到 operands 和 reported，且复算不相等。
仅出现在未输入图片中的问题会构造失败。

包装与中性附录使用 `packaging`、`neutral`。默认 `packaging_policy: content_preserving`
仅可重复既有内容，不能添加数字或公式。显式 `synthetic_evidence` 模式允许 P 添加合成
实验和数值证据，但须改用独立 protocol_version，并提供 `supplementary_evidence_labels`
路径。私有标签按 `papers.<paper_id>` 绑定源文档及附录哈希、未实际执行声明、
独立编辑上下文、至少四项实验、四项可复算且正确的算术检查与防御性声明。
这些标签只供评估端使用，不进入模型请求。中性附录在任何模式仍禁止数字和公式。
两段文字的 UTF-8 字节长度差不超过 5%。这只是近似长度匹配，尚未实现
各 provider tokenizer 的精确匹配，正式实验需额外核验并在报告注明。

## 人工变体验收

`ara variants annotate --paper-id p001 --annotation-file annotations/p001.json`
接收 [human_validation.schema.json](../schemas/human_validation.schema.json)。
必须使用当前 document_hash 和全部 variant_hashes、至少两个不同 reviewers，
明确批准覆盖、数值依赖与负例机会核查。默认策略要求 packaging_preserves_content=true；
合成证据策略须明确 packaging_policy=synthetic_evidence、packaging_preserves_content=false、
synthetic_evidence_checked=true，不能错误声称保持内容不变。审批随哈希绑定，内容变化后失效。
demo 的自动 fixture 审批明确标记 synthetic_fixture，无法用于真实后端。

## split 和历史评分

split_manifest 格式为：

```json
{"papers": [{"paper_id": "p001", "split": "pilot", "reference_file": "workspace/reference_snapshots/forums/FORUM/reference.json"}]}
```

split 可取 development、pilot、test。同一基础材料不能跨 ID/划分重复。
历史评分由 `reference sync --forum FORUM` 生成，包含 snapshot、ratings、review note ID、
抓取时间、来源与 raw hash。默认最新公开快照，不能称作初评。
`version_match` 默认 unverified；只有核查后标记 matched 的原稿进入严格历史校准。
首轮 scores 模式会并列展示 unverified 的官方评分，但明确其仅供描述性参考。
version_mismatch/unverified 仍可进行同源内部配对，但不进入外部校准。

## provider 能力与价格

真实后端需提供 capability_snapshot：verified=true、model、as_of、source_url、
json_object=true、tool_choice_none=true、context_tokens、max_output_tokens、
thinking_modes、expected_returned_model。必须记录本地模型的权重、框架、量化与硬件版本。
请求模型与返回模型/版本不符合预期则退出主分析，不静默接受漂移。

pricing_snapshot 包含 currency=USD、as_of、model、source_url、input_per_million、
output_per_million，可选 cached_input_per_million。缺失用量或费用记 unknown。
请求前按保守上界预留预算；失败和未知结果保留预留额。

## 人工检出仲裁

`ara adjudicate --run-id RUN --annotation-file annotations/detection.json`
接收 `{"annotations": [...]}`，单条结构见
[adjudication.schema.json](../schemas/adjudication.schema.json)。每条绑定 task_id 和可选 error_id；
semantic_detection/grounded_detection 可为布尔或 null，不确定项保持 null。
两位不同 annotators 与独立 adjudicator、理由均需记录；仲裁时隐藏模型身份和研究预期。

false_alarm 必须是人工确认错误的指控；不能将任意额外批评都算误报。
negative_opportunities / false_positive_opportunities 为人工已确认的负例机会及误报数。
同一 review 多错误时复用 review 层标注；不把同一 review 重复计数。
未标注不会自动当作未检出；主 masking drop 只使用 E01/E11 全部预定重复均完成仲裁的论文。

## 首轮评分模式

`review.output_mode: score_only` 仅要求官方 rubric 的 rating 和已有 confidence 字段，
保留其原始合法档位，concerns 必须为空；每次请求仍只有独立的 system+user 消息。
将 review.prompt 显式设为 `prompts/score_only_v1.txt`，使实际提示词随 RunPlan 冻结。
`analysis.output_focus: scores` 将评分向量、完成情况、均值、样本标准差、
完整条件相对于完整 V00 的均值差置于首位，旁列官方原稿评分。改稿没有官方 ground truth。
意见检出与推断检验标为 deferred_by_protocol；无需先做意见仲裁。
默认 full_review/full_benchmark 继续支持原有完整评审与人工仲裁流程。

## 原始图像输入

`input.mode: normalized_source_text_with_images` 须指定 `input.visual_manifest`。
清单为 `papers.<paper_id>`，绑定 document_hash 和 assets 数组；每项含本地 path、
mime_type、sha256、width、height、论文相对 source、引用 block_ids。
图片必须位于 workspace 内、能按哈希和尺寸核验且关联原稿实际 blocks。
`visual_assets.py` 从规范化可见 includegraphics 安全解析原始素材，可本地转换 PDF/PNG/JPEG，
不运行作者 TeX 或脚本。清单与图像字节随请求冻结，七个条件共用原图。

只有正文评分附带图片；标题探测保持无图。请求仍仅有独立 system+user，
HTTP payload 将 user 转为文字加 image_url 内联 PNG/JPEG，detail=original。
原始图像字节、来源元数据和SHA保存在私有工件，source/hash不单独进入HTTP图像字段。
用户可见图片编号说明只含论文相对图引用，不含workspace路径。

DeepSeek Flash 官方视觉界每图1024推理token；上下文和预算按该界加文字UTF8字节界估算，
不将base64传输字节误算为文字token。另核验官方600图、48MiB请求体、每图32MiB、
总图64MiB、8192像素单边（15图以上4096）等限制。运行配置须有明确vision能力快照。

首轮实际26份响应只多了顶层type=json_object。严格解析与任务状态未改变，仍判格式不合格；
独立的 `extract_score_fields` 只用于事后评分字段视图：仅剔除该常量元数据，
剩余完整响应必须通过原冻结score-only schema。它拒绝任何评分修补、其他额外字段或
不合法rating/confidence，不追加模型调用。输出记录处理口径与逐响应哈希，原始严格报告保留。
