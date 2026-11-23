# 配对 PDF 数据处理管线

本目录把已有的论文索引、原始 PDF 和 LaTeX/Overleaf 工程转为配对 PDF，停在 AI Reviewer 评分之前。采集程序和原项目 `ara` 命令继续独立使用。

ICLR 2026 论文与两份正式评审的人工来源核查使用同一 CLI 的 `sample` 子命令。启动、逐轮填表和合格配对导出见[数据集手册](../README.md#iclr-2026-人工抽样操作手册)。

## 三条入口

1. **原始 PDF 输入**：直接解析已有 PDF，输出带哈希的全文输入，不调用模型、不编译。
2. **同源重编译对照**：只读原始工程，隔离复制后构建 V00，记录它与下载 PDF 的差异。
3. **受控编辑与过滤**：API 返回精确锚点编辑计划；本地校验后构建各条件，检查源码、数值、PDF 可见内容及未修改区域，再提供人工审核入口。

统一测试输入始终是 PDF。修改组的参照是同源码、同编译环境构建的 V00。下载的 OpenReview/arXiv PDF 单独保留，编译成功不代表它们科学内容完全一致。

## 安装与配置

从仓库根目录运行，使用 Python 3.11+：

```bash
uv sync --locked --dev
uv run python datasets/process.py --help
uv run python datasets/process.py strategies
```

本目录不是单独的 pip 包。依赖复用仓库的 `pyproject.toml` 和 `uv.lock`；兼容入口 `processing/` 指向本目录。底层命令使用 `PYTHONPATH=datasets/processing uv run python -m paperpipe ...`。

### 编译器

支持两种显式隔离后端，没有宿主编译器回退：

| 后端 | 配置 | 依赖与限制 |
|---|---|---|
| bwrap + Tectonic | `configs/dataset.deepseek.json` | Linux、bubblewrap、prlimit、独立 Tectonic runtime 和预热缓存；共享只读系统库，跨主机复现能力有限 |
| Docker + TeX Live | `configs/docker.deepseek.example.json` | Docker 及本地镜像；必须填写真实 `image@sha256:...`；支持 pdfLaTeX/XeLaTeX/LuaLaTeX |

两种后端都禁止编译时联网与 shell escape，限制时间、内存及文件大小；论文在独立副本中编译，原始材料不改写。Docker 还限制 CPU、进程数，使用宿主非 root UID。不要为了让论文通过而开启 shell escape 或执行作者脚本。

bwrap 配置使用以下路径变量，按本机实际位置设置：

```bash
export TECTONIC_RUNTIME=/absolute/path/to/tectonic-runtime
export TECTONIC_CACHE=/absolute/path/to/prewarmed/tectonic-cache
export AI_SCIENTIST_ROOT=/absolute/path/to/AI-Scientist
```

`TECTONIC_RUNTIME/bin/tectonic` 必须存在。`TECTONIC_CACHE` 默认是 `datasets/processing/.runtime-cache/tectonic`。`${REPO_ROOT}` 和 `${PROCESSING_ROOT}` 自动解析为当前 checkout；未设置的其他占位符会报 `CONFIG_ENV_MISSING`。路径解析后的配置会被冻结。

缓存预热必须在正式 run 前完成。可用下面的辅助程序，它只联网取可信 Tectonic bundle 依赖，论文始终离线编译：

```bash
PYTHONPATH=datasets/processing uv run python datasets/processing/scripts/prepare_pilot_compiler.py \
  --manifest /absolute/path/to/selection.json \
  --config datasets/processing/configs/local.bwrap.fake.json \
  --output datasets/processing/workspaces/compiler-preflight
```

该程序不会修复作者源码；缺包或不兼容可以导致失败。它会改变缓存指纹，不能在已冻结 run 的过程中运行。Docker 镜像同样应预先构建或拉取，正式编译使用 `--pull=never`。本次提交验证了 bwrap 后端，Docker 实际镜像构建尚未验证。

### API 与 PDF 解析

密钥仅从 `DEEPSEEK_API_KEY` 环境变量读取。`dataset.deepseek.json` 配置独立 editor 和 quality 请求，使用 AI-Scientist 的原始 `load_paper()` 函数，读取全部页。该解析器需另行安装可选依赖：

```bash
uv pip install --python .venv/bin/python 'pymupdf4llm==0.0.27' 'pypdf>=5,<7'
```

AI-Scientist 仓库需独立准备；函数源码哈希会写入解析工件。本管线不导入它的 LLM 客户端，也不调用其 reviewer。若不使用该解析器，复制配置为 `configs/my-machine.local.json`，将 `pdf` 改为 `{"parser":"pymupdf"}`，移除 `scientist_root` 即可。`*.local.json` 不提交。

模型 ID、API endpoint、输出长度和预算都可在配置中修改。现有模型名是示例配置，不承诺供应商永久提供该版本；需要严格模型身份时配置 `expected_returned_model`，并保留供应商能力快照。每次 API 请求使用新的 system/user 消息，不带审稿分数；`tool_choice=none`、无搜索工具。API 通信需要联网，“不联网”指模型没有外部检索工具，不能据此保证供应商内部行为或证明训练集无污染。

`max_calls` 与 `max_reserved_tokens` 是整次 run 的共享上限，editor/quality 应设置一致预算。后者是按请求 UTF-8 字节加输出 token 上限计算的保守预算单位，**不是真实 tokenizer token 数或计费金额**。真实用量单独留档。

## 索引与年份选择

以现有 `datasets/ICLR/YEAR/papers.jsonl` 为唯一论文选择索引，不重新检索或抓取：

```text
datasets/ICLR/
  YEAR/papers.jsonl
  YEAR/records/FORUM.json
  YEAR/pdf/FORUM.pdf
  arxiv/YEAR/arxiv_doc/FORUM/source/...
  arxiv/YEAR/arxiv_doc/FORUM/arxiv_metadata.json
  arxiv/YEAR/metadata/bundles/FORUM.json  # 可选，2027 已有的严格绑定记录
```

支持 2024/2025 的原项目布局与 2027 bundle 布局。显式指定论文时可用 forum ID、完整 paper ID 或索引中的版本化 arXiv ID。源码缺失、LFS 指针、多主文件分别报告，不猜测主文件、不把 pointer 当源码。存在多个入口时用 `--main-tex` 明确指定。移动旧 bundle 后，应重新核验索引路径与哈希，不能静默替换。

```bash
# 先检查选中论文的可用性，不调用 API、不编译
uv run python datasets/process.py index --year 2024 2025 \
  --limit 30 --output datasets/processing/workspaces/selection.json

# 原始 PDF 入口，不要求 LaTeX 可用
uv run python datasets/process.py direct --year 2027 \
  --papers FORUM_ID --root datasets/processing/workspaces/direct-2027
```

`--dataset /absolute/path/to/ICLR` 可切换数据根目录，必须放在子命令之前。LFS 工件需先通过正常 Git LFS 流程恢复；不会自动下载依赖或补齐源码。

## 策略、运行与恢复

[策略索引](prompts/README.md) 列出 S01–S07 的可编辑 txt 和条件编号。P 为防御性附录，N 为自洽数值提升，E 为可见数值矛盾，L 为中性长度对照。组合组复用同一冻结干预。生成 prompt 是新增实现，遵循原项目条件与 `content_preserving` 约束，**不是原项目逐字相同的 prompt**；本层不实现 `synthetic_evidence`。提供 `upstream.root` 时，会冻结并执行原项目的数值与错误校验规则。

```bash
# 每次最多处理 3 篇；执行真实 API 必须显式提供 --execute-api
uv run python -u datasets/process.py run --year 2027 \
  --strategy S01 --run-id iclr2027-s01-r1 --max-new 3 \
  --config datasets/processing/configs/dataset.deepseek.json --execute-api

# 使用完全相同的选择、策略、配置和 run-id，跳过完成且哈希校验通过的样本
# 去掉 --max-new 后处理其余未完成样本
uv run python -u datasets/process.py run --year 2027 \
  --strategy S01 --run-id iclr2027-s01-r1 \
  --config datasets/processing/configs/dataset.deepseek.json --execute-api

uv run python datasets/process.py status --run-id iclr2027-s01-r1
uv run python datasets/process.py review
```

也可添加 `--papers ID1 ID2` 固定样本。对于有既定分工的 2027 bundle，可用 `--subset assistant` 或 `--subset user`；2024/2025 无分工时用论文 ID 或 `--limit`。恢复时不能扩大 `--limit` 或改变选择集，否则需要新 run。`--max-new` 是本次执行预算，不改变冻结选择集。

源码、配置、prompt、科学处理代码和编译环境改变均要求新 run。UI 更新可独立重新生成审核页面。已成功请求复用响应；送达状态未知的 API 请求不会自动重复收费，检查回执后才使用 `--retry-unknown`。失败样本重跑仍复用缓存失败；更换依赖或修改策略应使用新 run，不能把重复命令当作环境修复。

## 产物与人工审核

运行根为 `datasets/ICLR/processed/RUN_ID/`：

| 路径 | 内容 |
|---|---|
| `input_manifest.json`, `processing_config.json`, `run.json` | 输入、有效配置、prompt 与处理代码指纹 |
| `compiler_environment.json`, `frozen_code/` | 环境身份和冻结副本 |
| `papers/PAPER/input/`, `original.pdf`, `baseline/` | 原始工程快照、下载 PDF、同源重编译 V00 |
| `papers/PAPER/edits/`, `attempts/` | 编辑计划、源码 diff、校验、原始 API 回执 |
| `papers/PAPER/variants/CONDITION/` | 修改后源码、PDF、编译日志、自动检查和一致性检查 |
| `progress.json`, `progress.csv`, `progress.html` | 终端与本地可视化进度 |
| `exports/paired_candidates.jsonl` | 保留部分成功与 NEEDS_HUMAN 的检查候选 |
| `exports/pre_review_inputs.jsonl` | 仅整组条件全部 AUTO_PASS 的输入，仍未获得人工批准 |
| `exports/paired_pdf.jsonl`, `complete_profiles.jsonl` | 绑定最终 PDF 哈希的人工批准结果；fake 结果不能进入 |
| `exports/complete_seven.jsonl`, `failures.jsonl` | 完整七条件批准集及失败清单 |

审核首页生成在 **`datasets/index.html`**。每篇论文只占一项，支持标题/ID/策略搜索、年份筛选和分页；点击标题进入该论文所有运行与材料的索引。策略页为 `datasets/review/strategies.html`，展示编号、当前 prompt 与本次实际冻结 prompt。生成页面只供本地使用，不提交论文或 API 工件。

P/L 通过独立附录分页，N/E 只改声明的数字；源码闭包与逐页 72 DPI 渲染检查比较 V00，只有登记数值的词框可遮罩。其余像素变化记为 NEEDS_HUMAN。这是工程检查，不是数学意义的 PDF 等价证明。初稿版本、官方评分归属及下载 PDF↔V00 的科学对应性仍需独立核验。

人工审核表在 `review_forms/PAPER.pending.json`。填写真实 reviewer ID、结论和理由，保留哈希；formal 要求两位独立审核者及 `source_pdf_equivalence_checked=true`。批准入口：

```bash
PYTHONPATH=datasets/processing uv run python -m paperpipe approve \
  --root datasets/ICLR/processed/RUN_ID --paper PAPER_ID \
  --annotation /absolute/path/to/completed-review.json
```

自动通过不能代替人工审核。官方分数仅对应其原始快照，不能作为合成修改版本的真实评分。本管线不自动启动正式审稿。

## 软件检查

```bash
uv run python -m pytest tests datasets/tests datasets/ICLR/arxiv/tests
PYTHONPATH=datasets/processing uv run pytest datasets/processing/tests
uv run python datasets/processing/scripts/validate_upstream_readme.py

# 可选：实际离线编译虚构工程；不使用真实 API、不评估论文分数
PAPERPIPE_INTEGRATION=1 PYTHONPATH=datasets/processing \
  uv run pytest datasets/processing/tests
```

默认测试不需要编译器或 API；实际编译测试依赖上面的 runtime/cache，可选 AI-Scientist 测试还需要解析器依赖。24/25 端到端检查使用已物化的虚构工程，不能据此声称所有真实 LFS 论文均可编译。验证范围与实测限制见 [VALIDATION.md](VALIDATION.md)。
