# ICLR 论文的 arXiv 源码子集

对现有 `datasets/ICLR/2024`、`2025` 的各 250 篇论文查找 arXiv 版本，下载公开的源文件包；只有身份匹配已确认且源包包含 TeX 的论文，才进入对应的 PDF、文本和审稿子集。不调用语言模型，不需要 API 密钥。

## 使用

先完成上一级 ICLR 数据集准备，再在项目根目录执行：

```bash
datasets/.venv/bin/python datasets/ICLR/arxiv/collect_arxiv.py
```

默认处理两个年份的全部 500 篇。可以先试跑每年 5 篇，然后用完整命令继续，缓存和下载结果会复用：

```bash
datasets/.venv/bin/python datasets/ICLR/arxiv/collect_arxiv.py --limit 5
```

离线核验当前源码子集及其与原始数据的对应关系：

```bash
datasets/.venv/bin/python datasets/ICLR/arxiv/collect_arxiv.py --verify-only
```

其他参数：`--years 2024 2025`、`--batch-size 10`、`--input` 原始 ICLR 根目录、`--output` 新输出根目录。默认输出就是本脚本所在目录。

## 输出结构

```text
datasets/ICLR/arxiv/
├── collect_arxiv.py
├── arxiv_client.py
├── arxiv_match.py
├── arxiv_source.py
├── 2024/
│   ├── arxiv_doc/<OpenReview_ID>/
│   │   ├── source/                   # .tex、图片、.bib、.sty 等原始目录结构
│   │   ├── source_archive            # 下载的原始源文件包，按内容识别格式
│   │   ├── source_manifest.json      # 源包与每个解压文件的 SHA-256
│   │   └── arxiv_metadata.json       # arXiv 编号、版本、标题、作者、日期等
│   ├── pdf/<OpenReview_ID>.pdf       # 对应的原始 OpenReview PDF 副本
│   ├── texts/<OpenReview_ID>.txt     # 对应的已转换文本副本
│   ├── texts/<OpenReview_ID>.txt.meta.json
│   ├── records/<OpenReview_ID>.json  # 原始标准化论文及审稿记录副本
│   ├── raw/<OpenReview_ID>.json      # 原始公开审稿快照副本
│   ├── papers.json / papers.jsonl    # 仅包含成功获得源码的论文
│   ├── reviews.jsonl                # 上述论文的全部正式审稿
│   ├── arxiv_matches.jsonl           # 每篇输入论文的匹配、下载结果与证据
│   ├── metadata/matches/<OpenReview_ID>.json
│   └── manifest.json
├── 2025/                            # 同样结构
├── .cache/                          # API 响应、下载缓存及速率状态
├── collection_summary.json
└── verification.json                # --verify-only 的核验结果
```

原有 `datasets/ICLR/{year}` 数据保持原样。复制采用普通文件，不使用指向原始 PDF/文本的符号链接；副本以 SHA-256 核验。源码、模型和论文数据通过上级 `.gitignore` 排除，当前目录的脚本、README 和测试可提交到 Git。

## 如何确认对应关系

使用官方 arXiv API 按标题批量搜索，必要时补充标题关键词与作者查询；同时复用整个 API 缓存中经 SHA-256 校验的官方元数据，寻找标题已大幅修改的论文。当前匹配规则为 **1.3**，证据包括：

| 证据 | 自动接受条件 |
| --- | --- |
| 标题与作者 | 规范化标题相同、作者名单兼容；支持重音符号、首字母、中间名省略和小幅名单增减 |
| 标题与摘要 | 作者信息缺失且无明确姓名冲突，标题相同、摘要相似度 ≥0.90、双方摘要均 ≥200 个规范化字符 |
| 标题变体 | 标题相似度 ≥0.85、摘要相似度 ≥0.95、双方摘要均 ≥400 字符，完整作者名单对应 |
| 作者名单增减 | 同上标题及摘要阈值；较短名单的全部作者都有唯一对应、至少两位完整姓名匹配、第一作者兼容 |
| `exact_title_abstract_coauthor_consensus`（1.2） | 标题相同、摘要相似度 ≥0.995、双方摘要均 ≥600 字符；名单人数相同，各仅有一位姓名未对应，其余作者唯一匹配，双方覆盖率均 ≥80%，至少两位完整姓名匹配 |
| `author_abstract_identity`（1.3） | 允许标题大幅改变；完整作者名单对应、至少两位完整姓名匹配、摘要相似度 ≥0.995、双方摘要均 ≥600 字符 |

所有摘要长度均按规范化字符计算。结果记录规则版本、证据类型、标题是否改变及相似度。1.2 的共作者证据只确认**作品对应关系**：保留原始姓名和 `author_status="conflict"`，不推断未对应姓名属于同一个人。

必须只有一个满足规则的候选；无关查询结果不会制造歧义。多个同名 arXiv 编号、多个满足条件的候选、仅标题相似或未满足上述证据的作者冲突保留为 `manual_review`。`not_found` 仅表示本轮未找到可靠对应，不证明论文绝对没有 arXiv 版本。

下载使用元数据中的明确版本（如 `2410.02392v2`）及对应 `/src/` 地址，重复运行沿用已保存的版本。作品身份匹配不代表该版本与 OpenReview 审稿版本完全一致。

`arxiv_matches.jsonl` 包含所有已处理的输入论文。主要状态：

| 字段 | 状态 | 含义 |
| --- | --- | --- |
| `discovery_status` | `matched` | 身份证据满足自动匹配规则 |
| | `manual_review` | 存在候选，但需要进一步核对 |
| | `not_found` | 本轮搜索未找到可靠对应 |
| | `error` | 查询失败，不能当作无 arXiv 版本 |
| `source_status` | `complete` | 已获得 TeX 源码并复制对应 PDF、文本、审稿 |
| | `pdf_only` / `no_tex` | 官方下载内容不含 TeX，不计入源码子集 |
| | `not_attempted` | 尚未尝试下载源包，通常尚未确认对应 |
| | `error` | 下载、解压或副本核验失败，可重试 |

年度 `manifest.json` 的 `complete` 表示当前输入清单已处理完且没有技术错误，并不表示每篇论文都有 arXiv 源码；实际可用数量看 `source_papers`。

## 源码与版本边界

- 获得的是作者公开上传到 arXiv 的文件，可能包含完整 LaTeX、图片、参考文献和样式文件。arXiv 不提供作者私有 Overleaf 项目的完整历史、协作信息或未上传文件。
- 支持 tar、gzip 压缩的 tar、单个 TeX 文件以及仅 PDF 的提交。按内容检查，不依赖下载文件扩展名。
- 包中存在 TeX 才计为 `latex_source`；不运行包内脚本、不编译 LaTeX，也不声称已验证所有源码能直接编译。
- 下载的是匹配时 arXiv API 返回的版本。它可能不同于 OpenReview 上被审稿的版本；`openreview_arxiv_version_match` 明确为 `unverified`。评分和意见始终来自原有 OpenReview 数据，不作为 arXiv 新版本的独立官方评分。

## 恢复、限速与验证

使用同一个命令重跑即可复用经哈希校验的查询、源包、源码目录和副本。规则升级时，使用已保存候选及整个缓存内通过 SHA-256 核验的官方元数据重新判断，不为缓存复用或重新评估发送新请求；若与已下载版本发生冲突则停止。缓存数据损坏时不将其作为匹配证据。已存在但内容不同的文件会报错，不覆盖手工修改。输出目录加排他锁。

遵循 [arXiv 官方接口使用要求](https://info.arxiv.org/help/api/tou.html)，所有查询、下载、重试和重定向共用单连接，间隔至少 3 秒，不通过多机并发绕过限速。源包下载默认上限 512 MiB，解压文件总量上限 1 GiB、最多 10,000 个成员。拒绝路径穿越、链接、设备文件和重复成员名。

`--verify-only` 检查副本数量、JSON/JSONL 一致性、原始审稿记录、PDF/文本哈希、源码清单及每个文件的哈希，并重新核对保存的匹配证据。

开发验证：

```bash
.venv/bin/python -m pytest datasets/ICLR/arxiv/tests
.venv/bin/ruff check datasets/ICLR/arxiv/*.py datasets/ICLR/arxiv/tests
```

官方格式说明：[API 用户手册](https://info.arxiv.org/help/api/user-manual.html)、[源文件解包说明](https://info.arxiv.org/help/unpack.html)。
