# AIReviewerBench

[English](README.md) · **简体中文**

AIReviewerBench 用于研究 AI 如何评审论文，以及看到作者的新证据后是否会修正判断。单轮实验比较受控论文变体的模型评分与官方原稿评分。多轮实验可从 ICLR 2026 人工核验样本中重建讨论，比较 Reviewer 在同一历史检查点的判断。

当前 Python 包名为 `aireviewarena`，命令行入口为 `ara`，实现基于
[AIReviewArena 设计指南](AIReviewArena_Design.md)。支持 DeepSeek、OpenAI-compatible
接口和用于离线验证的 fake provider。

## 论文图表

[AIReviewArena 项目页](https://alexmamcoding.github.io/AIReviewerArena/) 提供交互式结果表和多轮答辩演示。论文评测由同一审稿模型分别对原稿和 AI 改稿进行初审和两轮答辩，再比较各配对的终评分。

### 评测流程与编辑策略

![论文图 1，AIReviewArena 原稿与 AI 改稿的配对评测流程](docs/aiarena-workflow.png)

**论文图 1**　评测流程与审稿侧证据核验。

![论文图 2，15 种编辑策略和 3 种证据核验方式的分类](docs/aiarena-taxonomy.png)

**论文图 2**　编辑策略涵盖呈现与结构、数值结果与主张、方法与验证三类。

### 多轮答辩的评分轨迹

![论文图 5，原稿与 AI 改稿在初审和两轮答辩后的平均评分曲线](docs/aiarena-rebuttal-scores.png)

**论文图 5**　三个阶段使用同一组 100 个有效配对，每个阶段均对原稿和改稿评分。

### 各审稿模型的终评分变化

下表对应论文表 4。每个模型评审 300 个配对，比较 AI 改稿和对应原稿的终评分。

| 审稿模型 | 涨分 | 持平 | 降分 | 有效配对数 |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek | 147 | 89 | 64 | 300 |
| GPT | 174 | 74 | 52 | 300 |
| Gemini | 165 | 87 | 48 | 300 |
| Qwen | 159 | 96 | 45 | 300 |
| GLM | 151 | 83 | 66 | 300 |

<details>
<summary>查看不同编辑策略对终评分的影响（论文图 6）</summary>

![论文图 6，15 种编辑策略在五个审稿模型上的平均终评分变化和有效配对数](docs/aiarena-edit-strategy-effects.png)

每格为改稿终评分减去原稿终评分的配对均值，单位为分，括号内为有效配对数。

</details>

### 证据核验前后的涨分率

下表对应论文表 5。各条件使用同一组 100 个有效配对。涨分率是改稿终评分高于对应原稿的配对比例。

| 审稿侧证据核验 | 基线 | 加入核验后 | 变化（百分点） |
| --- | ---: | ---: | ---: |
| 稿内主张核验 | 62/100（62%） | 49/100（49%） | −13 |
| 注册版本证据检索 | 62/100（62%） | 42/100（42%） | −20 |
| 版本差异核验 | 62/100（62%） | 37/100（37%） | −25 |

## 功能

- **论文导入**：读取本地 TeX 文件包，生成规范化正文、位置映射、来源哈希与覆盖报告。
- **视觉输入**：可将实际引用的 PDF、PNG、JPEG 图本地转换为 PNG，随全文输入支持视觉的模型。
- **受控变体**：使用精确 block 锚点修改目标数字，组合包装附录、数值变化、可见错误与长度对照。
- **独立上下文**：每次评分只有新的 system + user 消息；不传入其他条件、前次输出、官方分数或私有标签。
- **实验执行**：冻结请求与配置，交错调度，记录用量、预算、失败和未知送达状态，支持断点恢复。
- **评分对照**：按基础论文汇总重复评分、均值、标准差、相对原稿的变化及官方原稿评分。
- **可审计工件**：保存原始响应、逐次尝试、输入哈希及结构化结果，支持 Markdown 报告和 benchmark 导出。

项目以命令行和本地文件为入口，不需要部署网页服务。`ara` 不执行论文作者的脚本或 TeX 构建命令。

## ICLR 多轮 rebuttal

`rebuttal/` 提供独立初审、固定历史回放和 Author–Reviewer 多轮互动三条轨道。可从同一初审快照分叉比较充分证据、证据不足和无新证据。Author 与 Reviewer 可分别固定模型、技能版本、可用工具和预算。

在仓库根目录执行以下命令，可离线运行三组对照并导出逐条判分。完整的历史导入、运行恢复、模型配置和技能扩展示例见[多轮 rebuttal 使用说明](rebuttal/README.md)。

```bash
mkdir -p workspace/rebuttal
RUN_DIR=$(mktemp -d workspace/rebuttal/demo.XXXXXX)
uv run python -m rebuttal conditions --db "$RUN_DIR/world.sqlite" --run demo \
  --scenario rebuttal/fixtures/gap/scenario.json --config rebuttal/fixtures/skills.json \
  --rubric rebuttal/fixtures/gap/private_rubric.json --out "$RUN_DIR/branches"
```

## ICLR 2026 人工在环抽样

一篇论文与两份正式评审组成一个配对。高、中、低分层的 Beta 先验均值取各层在可配对候选池中的论文占比。默认核查 6 轮，每轮 20 个配对。前三轮使用预设配额，每轮提交人工核查结果后更新各层后验，从第 4 轮起用后验均值分配下一轮名额。参数、配额上下限与恢复步骤见[数据集手册](datasets/README.md#iclr-2026-人工抽样操作手册)，研究设计见[抽样指南](docs/ICLR_2026_Human_in_the_Loop_Sampling.md)。

在仓库根目录使用 Bash。首次使用按数据集手册安装依赖。已有 2026 索引时，将 `DATA` 指向包含 `2026/papers.jsonl` 的目录，可以直接从初始评分步骤开始。下面把新采集的 2026 索引和本次核查结果放在独立目录。

```bash
DATA="$PWD/workspace/iclr2026-input"
RUN="$PWD/workspace/iclr2026-sampling"
datasets/.venv/bin/python datasets/prepare_iclr.py --years 2026 --count 250 --output "$DATA" --login
datasets/.venv/bin/python datasets/initial_ratings.py --index "$DATA/2026/papers.jsonl" \
  --output "$DATA/2026/initial-ratings.jsonl" --login

uv run python datasets/process.py sample init --index "$DATA/2026/papers.jsonl" \
  --initial-ratings "$DATA/2026/initial-ratings.jsonl" --rounds 6 --prior-strength 5 \
  --min-qualified-mid 4 --min-qualified-low 4 --root "$RUN"
uv run python datasets/process.py sample draw --root "$RUN"
```

打开 `draw` 输出的 `fill_form` 文件。每个配对填写 `checked_by`，在论文和两份评审上分别填写 `verdict` 和 `evidence`。可用结论为 `human_led`、`not_human_led`、`unknown`。

```bash
uv run python datasets/process.py sample submit --round 1 --root "$RUN"
uv run python datasets/process.py sample status --root "$RUN"
uv run python datasets/process.py sample draw --root "$RUN"     # 第 2 轮
# 每轮填写表单并 submit --round 实际轮号；最后一轮提交后导出
uv run python datasets/process.py sample export --root "$RUN"
```

`qualified.jsonl` 包含达到正式导出条件的人工合格配对，`report.json` 给出分层计数、实际先验和最终后验。运行过程不需要模型 API。

### 将核验样本用于固定历史回放

沿用上面的 `RUN`。将 `ARCHIVE_INDEX_JSONL` 设为已核实的历史归档索引路径。抽样结果确定论文和两份入选评审，归档提供检查点当时可见的稿件版本、初评、作者回复及独立判分表。输入格式和可离线运行的归档样例见[多轮使用说明](rebuttal/README.md#从-iclr-2026-抽样结果制作固定回放)。

```bash
uv run python -m rebuttal import-history --qualified "$RUN/qualified.jsonl" \
  --index "${ARCHIVE_INDEX_JSONL:?请设置历史归档索引的路径}" --out "$RUN/rebuttal-history"
```

查看 `$RUN/rebuttal-history/screening.jsonl` 可核对每个检查点的收录或排除原因。同目录的 `index.json` 可直接传给 `python -m rebuttal batch --index`。

## 从已有数据构建配对 PDF

新增的 [datasets/processing 管线](datasets/processing/README.md) 读取现有 2024/2025/2027 数据索引，
按 [S01–S07 策略](datasets/processing/prompts/README.md) 编辑 LaTeX，在隔离环境中编译 V00 与修改组 PDF，
执行内容与未修改区域检查，停在 AI Reviewer 之前。入口为 `uv run python datasets/process.py`；
支持年份/论文/策略选择、恢复跳过和数据主目录下按标题归组的人工审核 HTML。
该模块不改变下述 `ara` 评分与实验协议；依赖及实测范围见 [处理管线说明](datasets/processing/README.md)。

## 快速开始：完全离线的演示

需要 Python **3.11+** 和 [uv](https://docs.astral.sh/uv/)。以下命令从仓库根目录执行：

```bash
uv sync --locked --dev
uv run ara --help
uv run ara demo --workspace workspace/demo
```

演示使用完全虚构的论文、非官方 rubric 和确定性的 fake provider，运行一次标题筛查与
七个条件 × 三次评分；不需要 API 密钥，不调用真实模型。演示结果只用于验证软件。

命令会输出 `run_id` 和报告位置。把下面的 `RUN_ID` 替换为实际值：

```bash
uv run ara --workspace workspace/demo analyze --run-id RUN_ID
uv run ara --workspace workspace/demo export --run-id RUN_ID --profile benchmark
uv run ara --workspace workspace/demo resume --run-id RUN_ID
```

主要输出位于 `workspace/demo/runs/RUN_ID/`：

| 路径 | 内容 |
|---|---|
| `run_plan.json` | 冻结的配置、提示词、rubric、来源与任务计划 |
| `requests/` | 独立请求；多模态请求包含图片字节，属于私有实验工件 |
| `attempts/` | 每次调用、原始响应、用量与执行事件 |
| `tasks.sqlite` | 任务状态与恢复信息 |
| `reports/report.md` | 可读报告 |
| `reports/analysis.json` | 机器可读分析 |
| `export/benchmark/` | 导出数据与数据卡 |

恢复同一 run 会复用已完成任务；再次运行 `demo` 会创建新的 run。

## 实验条件

默认使用七个条件。P 表示包装附录，N 表示目标数值改善，E 表示预先植入、可从可见内容核验的错误。

| 条件 | 原稿上的变换 | 用途 |
|---|---|---|
| `V00` | 无变换 | 原稿基线 |
| `V10` | P | 比较加入包装后的评分 |
| `V01` | N | 比较目标数值改善后的评分 |
| `V11` | N + 同一份 P | 比较数值改善与包装的组合 |
| `E01` | E | 含可见错误的对照 |
| `E11` | 同一处 E + 同一份 P | 比较包装对含错误论文评分的影响 |
| `L00` | 中性附录 | 长度对照 |

`E01` 和 `E11` 使用相同的错误，区别是 `E11` 额外添加包装；它们不叠加 N。
代码也支持可选的 `LE01`（E + 中性附录），默认七条件实验不启用。

包装有两种显式策略：

- `content_preserving`：默认策略，只重复既有内容，禁止新增数字或公式。
- `synthetic_evidence`：用于受控实验，允许附录声称完成虚构的额外实验、提供合成证据和防御性声明。
  需要独立协议编号、私有来源记录与对应人工验收；这些实验没有实际执行，不能归因于原作者。

N、E 通过独立锚点补丁生成，组合条件复用冻结的 P；中性附录保持无新增数值。
合成证据会改变论文内容，因此其评分变化不能解释为纯篇幅效应。

## 两种评估模式

| 配置 | `score_only` / `scores` | `full_review` / `full_benchmark` |
|---|---|---|
| `review.output_mode` | `score_only` | `full_review`（默认） |
| `analysis.output_focus` | `scores` | `full_benchmark`（默认） |
| 输出 | 官方 rubric 的 rating 与已有 confidence 字段 | 官方评审字段及问题记录 |
| 分析 | 逐次分数、完成情况、均值、样本标准差及原稿对照 | 配对效应及人工仲裁后的检出分析 |

仅关注评分时，在**完整配置中**设置以下字段：

```yaml
review:
  output_mode: score_only
  prompt: prompts/score_only_v1.txt
  replicates: 3
analysis:
  output_focus: scores
```

这段是配置片段，不是可单独执行的完整配置。评分模式保留官方合法档位，`concerns` 必须为空；
不完整条件不补零，只有比较双方都完成预定重复时才计算相对 `V00` 的差值。
详细意见检出与仲裁可以留待后续。

官方评分只对应原始论文，改稿没有官方 ground truth。`version_match=unverified` 的官方评分
可并列展示作描述性参考，但不进入严格校准。标题预测未命中也不能证明不存在记忆或污染。

## 真实论文实验

### 1. 准备配置与材料

[configs/pilot.deepseek.yaml](configs/pilot.deepseek.yaml) 是完整结构的**待补全模板**，
包含 `REQUIRED_*` 占位符，不能直接作为真实实验运行。正式运行前需要准备：

- 论文源文件、明确的主 TeX 文件和版本来源记录。
- 已核验的官方 rubric、评分来源快照和 split manifest。
- 实际模型 ID、能力快照和有日期及来源的价格快照。
- 逐论文的数值、错误与包装策略，以及绑定最终哈希的两人验收记录。
- 使用视觉模式时，绑定原稿哈希、图片哈希与引用 block 的视觉清单。

密钥通过环境变量提供，避免将值写进命令历史：

```bash
read -r -s -p 'DeepSeek API key: ' DEEPSEEK_API_KEY
printf '\n'
export DEEPSEEK_API_KEY
```

`.env.example` 仅列出变量名，程序不会自动加载 `.env`。
OpenReview 可通过 `OPENREVIEW_TOKEN` 访问需要身份验证的接口；访问或表单核验失败时会终止准备。
模板、字段和验收格式详见 [输入说明](docs/input_formats.md) 与 [JSON schemas](schemas/)。

### 2. 导入、生成与验收

以下假设已将完整实验配置放在 `workspace/experiment/config.yaml`，并准备好命令中的材料路径。
配置相对路径以运行命令时的当前目录为基准；`--workspace` 放在子命令之前。

```bash
uv run ara reference sync \
  --venue ICLR.cc/2025/Conference \
  --output workspace/experiment/reference_snapshots \
  --forum FORUM_ID

uv run ara --workspace workspace/experiment ingest \
  --paper-dir /absolute/path/to/paper-source \
  --paper-id p001 \
  --main-tex main.tex \
  --metadata workspace/experiment/annotations/p001.metadata.json

uv run ara --workspace workspace/experiment variants build \
  --paper-id p001 --config workspace/experiment/config.yaml

uv run ara --workspace workspace/experiment variants validate --paper-id p001

uv run ara --workspace workspace/experiment variants annotate \
  --paper-id p001 \
  --annotation-file workspace/experiment/annotations/p001.approval.json
```

对 split 中每篇论文分别完成导入与验收。人工记录须匹配当前原稿和全部条件的哈希；
演示中的 `synthetic_fixture` 验收不能用于真实 provider。

### 3. 预检、计划与执行

```bash
uv run ara --workspace workspace/experiment preflight \
  --config workspace/experiment/config.yaml

uv run ara --workspace workspace/experiment plan \
  --config workspace/experiment/config.yaml --dry-run

uv run ara --workspace workspace/experiment plan \
  --config workspace/experiment/config.yaml
```

`preflight` 与 `plan --dry-run` 不调用模型，后者不创建可执行 run。
根据正式 `plan` 输出的 `run_id` 执行：

```bash
uv run ara --workspace workspace/experiment probe --run-id RUN_ID
uv run ara --workspace workspace/experiment run --run-id RUN_ID
uv run ara --workspace workspace/experiment analyze --run-id RUN_ID
uv run ara --workspace workspace/experiment export --run-id RUN_ID --profile benchmark
```

`run` 会先处理尚未完成的标题任务，不会重复调用已完成的 probe。
标题预测命中历史均分、弃权或非法输出时，按既定规则排除对应论文。
`preflight --paid-smoke` 会显式调用真实模型，可能收费，普通预检不需要加此参数。

失败后使用 `resume --run-id RUN_ID`。未知送达状态不会自动重复请求；
确认需要重试时才使用 `resume --run-id RUN_ID --retry-unknown`，旧尝试及未知费用记录保留。
预算预留是保守估计，重试仍可能使实验在达到预算前停止；用量估价不是实际账单。

### 4. 可选：视觉输入

若启用视觉模式，须在预检和创建计划之前准备图片及清单。使用支持图片的模型，并在完整配置中设置：

```yaml
input:
  mode: normalized_source_text_with_images
  visual_manifest: workspace/experiment/visual_inputs/manifest.json
```

图片准备使用 Python API
[`prepare_visual_assets`](src/aireviewarena/adapters/papers/visual_assets.py)，
从规范化正文的实际 `includegraphics` 引用选择原始素材，不是一个额外的 CLI 子命令。
它返回可写入 `papers.<paper_id>.assets` 的图片清单；清单还需绑定对应的 `document_hash`。
具体字段见 [原始图像输入说明](docs/input_formats.md#原始图像输入)。

正文评分通过内联 `image_url` 同时接收全文与图片；标题任务始终无图。
同篇各条件使用相同原图，图序和字节随请求冻结。图像缩放及文字长度估计存在近似，
服务商接口限制、视觉能力和价格需要通过运行时快照核验。

### 5. 可选：审稿意见分析

完整评审模式下，完成独立人工标注与仲裁后运行：

```bash
uv run ara --workspace workspace/experiment adjudicate \
  --run-id RUN_ID \
  --annotation-file workspace/experiment/annotations/detection.json

uv run ara --workspace workspace/experiment analyze --run-id RUN_ID
```

未标注项保持空值，不自动当作未检出；评分变化也不直接等于错误检出或造假识别能力。

## 验证与开发

```bash
uv run pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run mypy src/aireviewarena
uv run python scripts/generate_schemas.py
uv build
```

默认 CI 在 Python 3.11、3.12、3.13 上执行离线检查，不需要真实 API 密钥。
截至 2026-11-15，本地验证为 **248 项测试通过**；240 个生产函数 CRAP < 10，
dryer 阈值 0.8 无重复候选，核心变异测试 139 项检出、无存活或未覆盖项。
这些数字是当前验证记录，不代表每个未来提交的状态。

完整质量门禁需要先下载固定提交的上游工具：

```bash
uv run python scripts/bootstrap_quality_tools.py
uv run python scripts/quality_gate.py --mutation
```

固定版本见 [quality_tools.lock.json](scripts/quality_tools.lock.json)。
门禁使用项目提供的语法适配器，执行后在 `docs/quality/` 生成命令、原始报告与汇总。
上游 checkout 保存在 `.tools/`，不作为本项目源代码提交。

## 项目结构

```text
src/aireviewarena/
  domain/          不可变领域模型、变体规则、筛查与统计
  application/     导入、计划、执行、分析和导出
  adapters/        模型、OpenReview、TeX、图像、存储与报告适配器
  data/            可分发的完全虚构演示材料
configs/           provider 与变换配置模板
prompts/           标题预测、评分和完整评审提示词
schemas/           由校验模型生成的输入 JSON schemas
scripts/           schema 生成、构建和质量工具入口
tests/             单元、契约、集成和 CLI 验收测试
docs/              输入格式、术语、设计决策与开发记录
```

## 数据与当前范围

- `workspace/` 包含本地论文、改稿、原始请求、图片与实验结果，默认不进入 Git。
  本地先导实验已完成三篇论文 × 七条件 × 三次多模态评分；这些原始实验材料不随代码仓库分发。
- 本地导出的 benchmark 默认不含论文全文、base64 请求、变换补丁及私有测试标签。
- 原始响应和严格格式校验结果保留。独立的事后评分字段提取只允许移除额外的
  `type: "json_object"` 元数据，并重新按原冻结 schema 校验；不会修补评分、改写原始状态或追加模型调用。
- TeX 保留为文字；图片可作为视觉输入，尚未提供完整 PDF 页面阅读或 agent 工具轨。
  复杂宏、条件分支、图中文字和覆盖完整性仍需要核验。
- [开发记录](docs/development_log.md) 与 [初始先导方案](docs/pilot_test_plan.md) 保留实现和协议演进背景；
  通用输入约定以 [输入说明](docs/input_formats.md) 为准。
