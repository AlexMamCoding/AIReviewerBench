# ICLR 2024 / 2025 论文与官方审稿数据

## 数据构建与人工审核入口

已增加与采集解耦的 [processing PDF 构建管线](processing/README.md)：从已有的 2024/2025/2027 索引读取论文，按 S01–S07 策略修改 LaTeX，隔离编译配对 PDF，停在 AI Reviewer 前。运行入口为 `python datasets/process.py`，支持 `--year`、`--papers`、`--strategy` 和断点跳过。策略 txt 及编号见 [Prompt 索引](processing/prompts/README.md)，人工审核 HTML 位于 `datasets/index.html`（运行 `review` 后生成）。原项目 `ara` 的其他工作流保持原样。

`prepare_iclr.py` 从 OpenReview 官方 API 下载每年 250 篇 PDF，提取全文，并保存对应的公开正式审稿分数、意见和决定。整个流程不调用语言模型。

## 运行

在项目根目录执行（Python 3.11+、Linux、`uv`）：

```bash
uv venv datasets/.venv
uv pip sync --python datasets/.venv/bin/python datasets/requirements.txt
datasets/.venv/bin/python datasets/setup_ocr.py
datasets/.venv/bin/python datasets/prepare_iclr.py --login
```

登录时交互输入 OpenReview 账号和密码，输入不会回显。凭据与会话令牌不写入脚本、数据、日志或命令行参数。也可通过进程环境提供 `OPENREVIEW_TOKEN`，或成对提供 `OPENREVIEW_USERNAME` / `OPENREVIEW_PASSWORD`，然后省略 `--login`。匿名接口若要求验证，脚本会退出，使用官方登录重新运行即可。

默认参数：

```text
--years 2024 2025 --count 250 --seed 20261116 --workers 3 --interval 0.5
```

共享存储集群上，若登录/存储节点限制 CPU 配额，可在登录节点申请计算节点运行：

```bash
cd /share/home/AlexWen/AIReviewArena
srun --job-name=iclr-dataset --nodes=1 --ntasks=1 \
  --cpus-per-task=8 --mem=8G --time=02:00:00 --pty \
  datasets/.venv/bin/python -u datasets/prepare_iclr.py --login --workers 8
```

该任务只申请 CPU 与内存，不申请 GPU。计算节点需能访问共享目录与 OpenReview。相同输出目录设有排他文件锁，迁移前应先停止原进程；已下载的 PDF、公开审稿快照和成功文本可以复用。

脚本的默认输出相对于脚本本身定位，不受启动目录影响：

```text
/share/home/AlexWen/AIReviewArena/datasets/ICLR/
├── 2024/
│   ├── pdf/<forum_id>.pdf
│   ├── texts/<forum_id>.txt
│   ├── texts/<forum_id>.txt.meta.json
│   ├── papers.jsonl
│   ├── papers.json
│   ├── reviews.jsonl
│   ├── records/<forum_id>.json
│   ├── raw/<forum_id>.json
│   ├── metadata/catalog.json
│   ├── metadata/selection_plan.json
│   ├── metadata/pdf/<forum_id>.json
│   └── manifest.json
├── 2025/                         # 同样结构
└── verification.json
```

`ICLR/` 下的数据、OCR 模型和虚拟环境已通过此目录的 `.gitignore` 排除，采集脚本、依赖文件、Schema 和测试可以单独提交。arXiv 源码子集流程见 [ICLR/arxiv/README.md](ICLR/arxiv/README.md)，该目录的脚本和测试保留为可提交代码。

## 选样与版本

- 获取各年公开投稿清单，排除没有 PDF、撤稿和 desk reject 的条目；默认同时包含录用和拒稿论文，不人为平衡比例。
- 用 `SHA256(seed:year:forum_id)` 排序，在该固定顺序中选出有至少一个可解析官方 rating 的前 250 篇。不依据分数高低或主题筛选。
- 候选顺序保存在 `metadata/selection_plan.json`，原始投稿清单冻结在 `metadata/catalog.json`。改变种子或 `--accepted-only` 时，应使用新的 `--output` 目录。
- 没有公开评分的候选会记录排除原因。网络或解析失败不会伪装成成功，也不会在未知评分状态下静默替换候选；查看 `manifest.json` 后重新执行相同命令即可。
- 已选论文下载/转换失败时仍保留其审稿记录，占据固定样本位置，等待重试。只有 250 篇 PDF、文本和评分全部就绪才标记 `complete`。
- 保存的是抓取时公开的最新 review note，而非最初提交的审稿意见。优先使用投稿记录中的具体 PDF 附件路径，并保存下载来源和哈希；是否与最初审稿所读版本一致标记为 `unverified`。均分是脚本对官方评分计算的描述性统计，不是官方另行发布的综合分。

只需要录用论文时，使用新的输出目录：

```bash
datasets/.venv/bin/python datasets/prepare_iclr.py \
  --login --accepted-only --output datasets/ICLR_accepted
```

## 文本转换

沿用本地 `AI-Scientist/review_iclr_bench/iclr_analysis.py` 所调用的
`AI-Scientist/ai_scientist/perform_review.py::load_paper`：

1. `pymupdf4llm.to_markdown()` 提取全文 Markdown，保存为 UTF-8 `.txt`。
2. 失败、超过单个提取器 120 秒的处理时限或文本少于 100 字符时，回退到 `PyMuPDF.page.get_text()`。
3. 再失败时回退到 `pypdf.PdfReader`。
4. 为处理实际采集中遇到的无文本层 PDF，前三种方法均失败时，增加本地 OCR 回退：PyMuPDF 内置的 MuPDF/Tesseract 引擎，英文、300 DPI、整页识别。此项是对参考代码的补充，输出明确标记为 `pymupdf_ocr`；仍无法提取有效文本才记录失败。

读取全部页面，包含参考文献与附录。使用 `pymupdf4llm==0.0.27` 的本地传统提取流程；固定依赖见 `requirements.txt`。不使用自动布局模型下载或 LLM。文本提取，尤其 OCR，可能损失公式与复杂表格，原 PDF 始终保留。

`setup_ocr.py` 仅从 Tesseract 官方 `tessdata_fast/4.1.0` 下载约 4 MB 英文识别数据，核对固定 SHA-256 后放入被 Git 忽略的 `.ocr/tessdata/`。无需安装系统 Tesseract 命令；也可通过 `TESSDATA_PREFIX` 指定本地语言数据目录。提取阶段不下载模型；未准备语言数据时，常规提取仍可运行，需要 OCR 的论文会记录失败并等待重试。

每份文本的 `.meta.json` 保存实际提取器、版本、页数、字符数、PDF/文本 SHA-256 和回退记录。重复运行时只有缓存及哈希一致才跳过转换。每个 worker 为独立进程，避免在线程间共享 PyMuPDF 对象。

## JSON / JSONL 格式

[reviews.schema.json](reviews.schema.json) 定义每篇论文的 JSON Schema（Draft 2020-12，`iclr-reviews-1.0`）。

| 文件 | 单条记录 |
| --- | --- |
| `papers.jsonl` | 一篇论文、元信息、全部正式审稿、决定、评分汇总、文件路径及来源 |
| `papers.json` | 与 JSONL 内容相同的 JSON 数组 |
| `reviews.jsonl` | 一条正式审稿，带 `forum_id`、`year`、review ID，便于展开分析 |
| `raw/<forum_id>.json` | 公开投稿和论坛 notes 的 API 内容快照，用于复核 |
| `records/<forum_id>.json` | 独立的论文记录，便于断点恢复 |

每篇论文的主要字段：

- `forum_id`、`year`、`submission_number`、`title`、`authors`、`abstract`、`source_url`。
- `official_reviews[]`：每条保留 `id`、公开匿名签名、邀请 ID、原始时间戳、`content`（完整字段值）、`raw_content`（API 字段包装）和 `scores`。
- `scores.rating/confidence/soundness/presentation/contribution`：各含 `value`（解析后的数值或 null）和 `label`（官方原文）。意见中的 summary、strengths、weaknesses、questions 等字段全部保留在 `content`，包括会议新增的可选字段。
- `ratings`、`rating_mean`、`rating_count`、`official_review_count`：不填补缺失评分，不改变评分尺度。正式审稿条数可能大于有效评分条数。
- `decisions`、`meta_reviews`：与正式审稿分开保存，避免将作者回复或最终决定混入 reviewer rating。
- `files`：相对于该年份目录的 PDF、文本路径，SHA-256、页数、文本提取器等。
- `provenance`：抓取时间、API 来源、原始快照路径与哈希、版本匹配状态。

只有同时匹配年份、投稿编号、forum 和 `Official_Review` 邀请的 notes 才计入正式审稿。同一 note ID 的重复记录只计最新版本一次。仅存公开 notes 和公开字段，不解析匿名 reviewer 签名背后的真实身份。原始快照移除非公开字段、嵌入 details 和 `tauthor`，因此是公开内容投影，不是 HTTP 字节级原始响应。

## 断点恢复与核验

中断后重新运行相同命令：已冻结清单与公开 notes 直接复用，已下载 PDF 和已提取文本校验哈希后复用。每篇完成后保存独立记录，定期更新 `manifest.json` 和汇总文件。HTTP 429、5xx 和超时有有限重试；认证失败会停止。任务完成顺序不影响最终样本顺序，可用 `--workers 8` 提高本地转换并发数。

离线核验 500 篇的文件、评分来源和导出一致性：

```bash
datasets/.venv/bin/python datasets/prepare_iclr.py --verify-only
```

使用根项目的开发环境执行测试与风格检查：

```bash
uv run python -m pytest datasets/tests
uv run ruff check datasets/*.py datasets/tests datasets/ICLR/arxiv/*.py datasets/ICLR/arxiv/tests
uv run ruff format --check datasets/*.py datasets/tests datasets/ICLR/arxiv/*.py datasets/ICLR/arxiv/tests
```

查看进度：

```bash
python - <<'PY'
import json
from pathlib import Path
for year in (2024, 2025):
    path = Path('datasets/ICLR') / str(year) / 'manifest.json'
    if path.exists():
        data = json.loads(path.read_text())
        print(year, data['status'], data['complete_papers'], '/', data['count'])
PY
```

## 官方接口依据

- [OpenReview 获取投稿、审稿与论坛 notes](https://docs.openreview.net/how-to-guides/data-retrieval-and-modification/how-to-get-all-notes-for-submissions-reviews-rebuttals-etc)
- [OpenReview 官方 Python 客户端分页实现](https://github.com/openreview/openreview-py/blob/master/openreview/tools.py)
- [PyMuPDF4LLM 0.0.27](https://pypi.org/project/pymupdf4llm/0.0.27/)

## ICLR 2026 人工抽样操作手册

从仓库根目录运行。采集程序使用独立环境，抽样命令使用项目环境。首次安装：

```bash
uv sync --locked --dev
test -x datasets/.venv/bin/python || uv venv datasets/.venv
uv pip sync --python datasets/.venv/bin/python datasets/requirements.txt
datasets/.venv/bin/python datasets/setup_ocr.py
uv run python datasets/process.py sample --help
```

完整启动命令见[项目 README](../README.md#iclr-2026-人工在环抽样)。示例的 250 是采集的论文数。实际统计总体是本次指定索引内符合入池规则的全部论文；样本量或各层不足时，`init` 会输出缺口，并写 `pool-diagnostics.json`。可以扩大采集的 `--count` 后重新提取初始评分，再初始化新一批次。报告中的 `indexed`、`eligible`、`excluded` 分别给出原始索引数、可配对数和排除原因。

### 初始评分和固定配对

1. 采集器取得 `2026/papers.jsonl` 及对应的 `pdf/`、`records/`。它保留抓取时最新的公开官方评审。采集与评分提取均支持 `--login` 交互登录。
2. `initial_ratings.py` 对未修改过的正式评审使用创建时评分（服务端 `tcdate == tmdate`）。对于修改过的评审，查公开的创建编辑，要求 note ID 和创建时间吻合、编辑自身未被改写且评分公开。输出每条已确认的评分、forum ID、review ID 及出处。接口错误可用原命令续跑；已查过的结果按索引哈希缓存于输出旁的 `.cache/` 目录。需要重新查询已判定不可见的历史时可换输出文件名。[OpenReview Edit 说明](https://docs.openreview.net/getting-started/objects-in-openreview/introduction-to-edits)
3. 若已有经核实的初始评分归档，可作为 `--initial-ratings FILE` 输入，每行一条 JSON，例如下方格式。请把示意字段替换为实际值。每个评审只出现一次，`source` 填写可追溯的历史快照位置或创建编辑 ID。归档的出处由提供者核实。省略该参数时仅使用索引中可证明未改动的评分。
4. 进入候选池要求至少两份不同的正式评审，年份、投稿编号、论坛和评审邀请均对应，具有稿件 PDF SHA-256，且全部正式评审均有初始分。层别依据全部初始分的算术平均值，默认高 ≥ 7，中 ≥ 5 且 < 7，低 < 5；可在初始化指定 `--high-cutoff`、`--mid-cutoff`。按种子、forum ID 和 review ID 的 SHA-256 排序选出两份，独立于分数高低、输入行顺序和人工结果。两份供核查的评审正文来自冻结索引，分层分数来自初始版本。表单绑定正文快照和 PDF 哈希。

```json
{"forum_id":"实际论坛ID","review_id":"实际评审ID","initial_rating":6,"source":"初始评审历史快照位置"}
```

### 先验、配额与核查

设某层论文数为 `N_h`，可配对论文总数为 `N`。管线用 `s_h = N_h/N` 作该层的先验均值，以共同的先验权重 `k` 初始化 `Beta(k*s_h, k*(1-s_h))`。默认 `--prior-strength 5`，可以在启动前调整。这个设定将候选池占比作为核验产出率的初始估计；真实表现由逐轮人工记录更新。候选池占比在该批次内固定，变化的是后验估计和下一轮抽样配额。

- 默认 6 轮，可选 `--rounds 5` 至 `10`，每轮 20 篇。前三轮高／中／低依次为 7/7/6、7/6/7、6/7/7。自第 4 轮，各层保底 4、上限 10；按上一轮后验均值降序分配剩余名额，同均值按高、中、低顺序。候选有限时会为后续轮次保留足够库存。
- `draw` 在层内按种子和轮次随机排序、跨轮不放回。它输出 `round-01.json` 等核查表。重复 `draw` 返回尚未提交的同一轮，保留已填写内容。
- 人工填写每个配对的 `checked_by`，在三个 `items` 中各填 `verdict` 与具体 `evidence`，其余字段保留原值。对论文核查核心研究，对评审核查核心判断。三项均为 `human_led` 才合格；任一项为 `not_human_led` 则不合格；剩余情况为 `unknown`，依据填已查来源和未能确认的原因。分数只用于分层。表单片段示意为 `"verdict": "unknown", "evidence": "已查……，尚缺……"`。
- `submit --round N` 要求整轮填完，并核对样本、评审、PDF 版本和核查依据。相同提交可以重试；已接收的结果冻结在 `sampling.json`。中断后执行 `status` 查看已完成轮数、待填轮次及各层正式合格数缺口，再继续同一 `--root`。修改种子、阈值、索引、先验或轮数时使用新目录。
- 各层累计核查 `n`、确认合格 `x`、未知 `u`，后验为 `Beta(k*s_h+x, k*(1-s_h)+n-x)`。未知单列，计入调度用的未确认数。已核查样本真实合格比例的上下界为 `[x/n, (x+u)/n]`。例如 12 合格、3 不合格、5 未知对应 60%–85%。
- `status` 比较按原池占比和下一轮配额抽样的预期确认产出，给出每 20 对预计多确认的数量，以及按独立 Beta 后验模拟的比例差 95% 可信区间。该区间描述预期确认率之差；“未知”无法给出实测 AI 混入率。末轮后若剩余候选足够，可在报告中查看下一批的假设比较。

### 导出与后续使用

跑完计划轮次，且中、低层达到初始化指定的最低**已确认合格数**后，`export` 生成 `qualified.jsonl` 和 `report.json`。每条配对保留年份、forum ID、PDF 路径与哈希、层别、两份正式评审及其版本、初始评分出处、轮次、核查人与依据。完整候选池、排除明细、每轮预定配额、配对名单、三类计数及轮末后验都保存在 `sampling.json`。

如需把已核验论文交给现有 PDF 解析器，可从正式导出的配对中提取 forum ID，传给 `direct`。下面沿用项目 README 设置的 `RUN`、`DATA`，用 Bash 执行：

```bash
mapfile -t FORUMS < <(python -c 'import json, sys; print("\n".join(json.loads(line)["forum_id"] for line in open(sys.argv[1], encoding="utf-8")))' "$RUN/qualified.jsonl")
if (( ${#FORUMS[@]} )); then
    uv run python datasets/process.py --dataset "$DATA" direct --year 2026 \
      --papers "${FORUMS[@]}" --root "$RUN/direct"
fi
```

评测时以 `qualified.jsonl` 内冻结的两份评审作为参考，按层报告表现。采集规模、分层边界和正式导出门槛均应与报告一起保存。
