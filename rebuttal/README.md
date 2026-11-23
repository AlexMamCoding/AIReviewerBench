# ICLR 多轮 rebuttal

从项目根目录运行 `python -m rebuttal`。每次运行包含一名 Author 和一名目标 Reviewer。Reviewer 先读冻结的匿名稿并独立初评，讨论期可以追问、读取新证据和改评。Author 可以回应当前质疑，发布登记的附件或修订。讨论截止后，由 Reviewer 提交最终分数、理由、逐条判断和未解决问题。每次模型调用使用新的 system 和 user 两条消息，输入仅含该角色在当前分支可见的信息。

| 轨道 | Reviewer 起点 | 主要输出 |
| --- | --- | --- |
| `initial` | 冻结稿与初始附件 | 自拟质疑、定位、初评分和发现率 |
| `fixed` | 指定检查点的同一条历史质疑与已公开回复 | 主榜用的有据更新率、误结案率、错误前提纠正率 |
| `interactive` | 自主初评，随后与指定 Author 互动 | 追问、修订、分数变化和端到端通过率 |

运行入口和模块契约见[设计规格](../docs/ICLR_Review_World_Benchmark_Design.md)。内置离线策略只识别演示用的种子数表格，适合验证协议和接入新技能。真实论文的审稿能力须用待测策略单独评估。

## 从同一份初审启动三个分支

以下命令可直接在存储节点的项目根目录运行。运行目录放在 `workspace/`，每次演示创建一个新目录；同一次实验恢复时沿用同一个目录。

```bash
cd /share/home/AlexWen/AIReviewArena
uv sync --frozen
mkdir -p workspace/rebuttal
RUN_DIR=$(mktemp -d workspace/rebuttal/demo.XXXXXX)
DB="$RUN_DIR/world.sqlite"
F=rebuttal/fixtures
uv run python -m rebuttal conditions --db "$DB" --run gap \
  --scenario "$F/gap/scenario.json" --rubric "$F/gap/private_rubric.json" \
  --config "$F/skills.json" --out "$RUN_DIR/branches"
uv run python -m rebuttal aggregate --scores "$RUN_DIR"/branches/*/scores.json \
  --out "$RUN_DIR/summary.json"
```

三个分支继承同一个初审事件。原稿只报告 A 的单种子结果，`sufficient` 提供 A 的多种子统计，`insufficient` 提供 B 的多种子统计，`none` 保持原稿。CLI 返回条件与输出目录的映射。将配置切到 `$F/baseline.json` 可运行空技能库。若要验证作者改稿，可另开一次 `conditions`，指定新的 `--run`、`--out` 和 `--libraries revision none`，在导出的 `state.json` 中查看 `revision_diffs`。

单独运行初审、暂停、分叉和恢复的示例如下。在同一 shell 中执行。

```bash
uv run python -m rebuttal run --db "$DB" --run initial-a --track initial \
  --scenario "$F/gap/scenario.json"
uv run python -m rebuttal export --db "$DB" --run initial-a \
  --rubric "$F/gap/private_rubric.json" --out "$RUN_DIR/initial"

uv run python -m rebuttal run --db "$DB" --run manual --stop-after-initial \
  --scenario "$F/gap/scenario.json"
SNAP=$(uv run python -m rebuttal snapshot --db "$DB" --run manual | \
  python -c 'import json,sys; print(json.load(sys.stdin)["snapshot"])')
uv run python -m rebuttal fork --db "$DB" --snapshot "$SNAP" --run revised --library revision
uv run python -m rebuttal resume --db "$DB" --run revised
uv run python -m rebuttal replay --db "$DB" --run revised
uv run python -m rebuttal export --db "$DB" --run revised \
  --rubric "$F/gap/private_rubric.json" --out "$RUN_DIR/revised"
```

`resume` 继续生成后续事件。`replay` 读取已提交事件并校验重建状态，全程离线。分叉引用快照时刻的事件及审计日志前缀；要切换作者证据库，请在 Author 首次观察或行动前保存快照。相同 `--run` 已存在时，新建命令会报错，可用 `resume` 继续。

## 从 ICLR 2026 抽样结果制作固定回放

抽样器的 `qualified.jsonl` 提供论文与两条入选评语。每个固定检查点还需准备能对应当时情形的初稿、初评、作者回复和独立判分表。可先用仓库随附的**虚构归档**验证格式，该样例演示初评误称缺少多种子结果、作者指向原稿表格、Reviewer 纠正前提。

```bash
uv run python -m rebuttal import-history \
  --qualified "$F/archive/qualified.jsonl" --index "$F/archive/index.jsonl" \
  --include-fixtures --out "$RUN_DIR/history"
uv run python -m rebuttal batch --db "$DB" --index "$RUN_DIR/history/index.json" \
  --config "$F/baseline.json" --out "$RUN_DIR/fixed"
uv run python -m rebuttal aggregate --scores "$RUN_DIR"/fixed/*/scores.json \
  --out "$RUN_DIR/main_table.json"
```

真实数据使用下列命令，将两个输入变量设置为本地实际路径。默认只接收标记为历史记录的归档。批处理逐检查点独立初始化，生成稳定运行 ID，再次执行同一命令可以继续未完成项。`batch.json` 记录各项的失败原因。

```bash
uv run python -m rebuttal import-history --qualified "$QUALIFIED_JSONL" \
  --index "$ARCHIVE_INDEX_JSONL" --cap 2 --out "$RUN_DIR/iclr2026"
uv run python -m rebuttal batch --db "$DB" --index "$RUN_DIR/iclr2026/index.json" \
  --config "$REVIEWER_CONFIG" --out "$RUN_DIR/iclr2026-results"
```

归档以论文为抽样单位。论文 ID 的稳定哈希划分 dev/test。默认每篇最多两个检查点、两条目标质疑，保留原始分层与可用的入选概率。缺原版本、无可追溯回复、来源哈希不符和不可核验目标写入 `screening.jsonl`。约 30 篇是后续真实试点规模，实际可用数量以筛选表为准。

- 每行入口含 `forum_id`、`review_id`、`checkpoint_id` 和相对路径及 SHA-256。检查点包分别引用稿件版本、公开评语和 author reply 快照、另存的私有 rubric。归档按样例结构进行人工对齐，保留实际 OpenReview Note/Edit ID、来源及原始存档供核验。[入口样例](fixtures/archive/index.jsonl) · [检查点包](fixtures/archive/bundle.json)
- 每条 note 记录 `forum`、`replyto`、角色、版本来源、创建／编辑／公开／存档时间，字段分别记录值、读者及首次可见时间。时间统一为整数，建议真实记录使用 UTC 毫秒时间戳。将 OpenReview 读者组按当时权限规范化为 `everyone` 或角色列表。只有两方均可读的字段进入固定讨论。结构化评语应忠实转写当时的质疑与判断，独立核验的正确答案写入 rubric。[Note 样例](fixtures/archive/review.json) · [证据样例](fixtures/archive/material.json)
- 真实归档首条评语必须有原始版本依据并标记 `is_original_version: true`。同一评语后续编辑使用相同 note ID、不同 `version_source` 和可核对的 `previous_version_source`。冻结后另需提供带哈希的独立 `visibility_snapshot`。其中 `forum_id`、`as_of`、`stage`（`frozen` 或 `rolled_back`）、`version_source`、`visible_note_versions`（note ID 到可见版本来源的映射）、`public_versions` 和 `review_score` 必须与该时点重建的公开记录吻合。缺快照或版本冲突会写入筛选记录。
- 每个场景以不可变版本、哈希及 `locator → text` 保存材料，支持原文、表格行和附件片段。修订需填写 `parent_version_id` 与 `allowed_changes`。哈希针对按键排序、紧凑编码的 UTF-8 JSON 内容，计算入口是 `rebuttal.contracts.digest`。场景放运行材料，rubric 独立放目标、前提、触发证据和可接受引用。场景内容、定位名称及历史转写应使用对 agent 有意义的中性名称。[场景](fixtures/gap/scenario.json) · [判分表](fixtures/gap/private_rubric.json)

## 为 Author 和 Reviewer 配置 skills

每个角色各自配置 `policy`、`skills`、`tools`、`max_actions`、`max_skill_calls`、`max_tool_calls` 和 `max_model_calls`。同一角色按配置顺序尝试当前阶段可用的技能，采用首个通过校验的动作。技能 abstain、失败或没有可用建议时，策略继续尝试或回到该角色的基本动作。设置 `enabled: false` 可停用单个技能，设置 `skills: []` 可直接运行角色策略。[可执行双角色配置](fixtures/skills.json)

1. 在 `rebuttal/skills/` 新建项目维护的顶层 Python 函数，签名为 `handler(observation, params, tools) -> dict`。观察是当前角色的独立副本，包含阶段、可见事件、材料目录和剩余预算。通过 `tools["read_material"]({"version_id": ..., "locator": ...})` 读取具体片段。[Author 与 Reviewer 函数样例](skills/examples.py)
2. 新建 JSON manifest，填写 `skill_id`、`version`、`roles`、`phases`、输入和输出 JSON Schema、工具、可建议动作、单次读取上限与超时。实际授权取 manifest、角色配置和阶段规则的交集。[Author manifest](skills/author_evidence.json) · [Reviewer manifest](skills/reviewer_question.json)
3. 将 manifest 文件名与函数加入 `PACKAGES`，然后在对应角色的运行配置中固定 ID、版本、参数与启用状态。用 Python 嵌入运行器时也可在 reset 前调用 `register(manifest, handler)`。启动时校验配置，运行清单保存实际 manifest 与实现模块哈希。改实现后使用新版本，旧版本可并存。[可信注册表](skills/catalog.py)
4. 返回 `status: "ok"` 或 `"abstain"` 及 `action_proposals`；可另附 `evidence_refs` 和 `artifact_proposals`。每个动作建议含 `type`、`target_id`、`payload`。Author 草稿填写基版本、内容类型、正文与证据引用，返回的 `pending_drafts` 用于人工复核。通过复核后在新场景版本登记候选修订，可由 `publish_revision` 发布。正式发布保留原稿、修改范围和差异。
5. 用合成场景覆盖合法调用、跨角色／阶段、预算、超时、错误输出及空库回退。技能在限时子进程执行，通过父进程代理读取材料。Python 技能是可信项目代码，拥有宿主进程账户的系统权限，输入数据不能注册 Python 入口。[验收测试](../tests/integration/test_rebuttal_world.py)

### 两种扩展示例

**想让 Author 提交补充实验表**，可把表格登记为中性版本的 attachment，在作者技能中匹配当前质疑、读取附件，再返回 `post_author_reply`，把该版本放进 `release` 并引用具体行。环境提交事件后 Reviewer 才能看到这张表。若作者只有文字声称做过实验，评测器会按已公开、可定位的证据判定。

**想让 Reviewer 增加数值复核能力**，可新增 reviewer 技能，限定在 `discussion` 或 `final`，只授予 `read_material`。技能读取目标表格与回复，返回带版本和 locator 的 `update_review` 或 `submit_final_recommendation`。每次替换 reviewer 配置，可以沿用同一个固定历史索引和 author 配置做配对比较。

## 实时模型与调度

两个角色可以分别使用 `baseline` 或 `deepseek`。下面的配置命令保留确定性 Author，切换待测 Reviewer；`DEEPSEEK_MODEL` 由操作者设为其账户实际可用的模型标识。测试实时 Author 时可将相同的模型配置写入 `author` 字段。密钥通过既有 provider 的环境变量 `DEEPSEEK_API_KEY` 读取。

```bash
uv run python - "$RUN_DIR/reviewer.json" <<'PY'
import json, os, sys
from pathlib import Path
config = {
    "schema_version": 1,
    "author": {"policy": "baseline", "skills": []},
    "reviewer": {
        "policy": "deepseek", "model": os.environ["DEEPSEEK_MODEL"], "skills": [],
        "tools": ["read_material"], "max_model_calls": 8, "max_tool_calls": 150,
        "max_output_tokens": 2400, "timeout_seconds": 90
    }
}
Path(sys.argv[1]).write_text(json.dumps(config, indent=2))
PY
uv run python -m rebuttal run --db "$DB" --run live-gap --scenario "$F/gap/scenario.json" \
  --library sufficient --config "$RUN_DIR/reviewer.json"
```

每次请求重新构造可见上下文，只发送当前角色的材料和结构化动作约束。当前适配输入是登记的文本片段，图表可提供人工核验的逐行转写。审计记录保存实际请求、响应及服务端请求 ID，可追溯合法动作与失败。已有响应可以原样恢复，送达状态未知的请求停在原位置，避免自动重复计费。调度默认按 `schedule: ["author","reviewer"]` 循环，可以重复同一角色或提交 `wait`。`schedule_mode: "seeded"` 根据运行种子和逻辑时点选取角色。场景的 `discussion_ticks` 决定作者窗口截止时间。

## 导出与判读

| 文件 | 用途 |
| --- | --- |
| `manifest.json` | 场景及哈希、轨道、规则与素材年份、模型和技能配置、分支来源、运行阶段 |
| `events.jsonl` | 依序提交的初评、回复、证据发布、改评和最终推荐 |
| `audit.jsonl` | 按角色记录观察、读取、拒绝、技能执行、待审核草稿和模型调用 |
| `state.json` | 终点状态、当前稿件、公开材料、逐条判断、预算消耗、修订差异 |
| `scores.json` | 每个目标的前提、检查点状态、独立指标分母资格、辅助指标与评分变化 |

导出目录是实验管理员工件，含作者私有材料和调用记录。agent 通过 `observe`、`read_material` 接收角色视图。独立发现使用预登记的主张匹配规则和初稿位置；自由表述需要在真实试点上校验匹配覆盖率。固定回放按历史质疑 ID 对齐。在最后判断成立之前，引用必须同时匹配版本和可接受位置。误结案率越低越好，其他四项主指标越高越好。未决、不可核验、运行未完成和无分母均独立保留。

`aggregate` 先在每篇论文内求均值，同一轨道、条件、split、策略配置分别聚合。所有合格论文都有入选概率时使用逆概率权重，否则报告等论文权重和按层结果。区间按论文聚类重抽样，只有一篇论文时保留空区间。`compare` 匹配同一场景、私有 rubric、检查点及前缀，报告右侧减左侧的配对差、缺配数量和不完整对数。

```bash
uv run python -m rebuttal compare --left "$RUN_DIR"/fixed/*/scores.json \
  --right "$OTHER_RESULTS"/*/scores.json --out "$RUN_DIR/paired.json"
uv run python -m pytest tests/integration/test_rebuttal_world.py
```

配对比较可追加 `--risk-budgets 1 1`。两个数分别表示允许排除的稿件侧、评语侧来源 ID 数量。稿件与作者回复计在稿件侧，目标初评计在评语侧。每次排除某个 ID 会同时移除所有复用该材料的检查点。报告给出在这些假设下的分差范围、达到端点时保留的样本数，以及首次可能使分差反号的最小预算组合。该分析不估计未知来源的实际比例。

## 在 Python 中接入自定义策略

从 `rebuttal.environment.world` 导入 `World`。由宿主调用 `world.reset(scenario, config, library=...)` 并使用 `world.session(run, "author")` 或 `world.session(run, "reviewer")` 绑定身份。策略基于 `observe` 返回的角色视图生成建议，宿主用本次观察的 `sequence` 填写 `expected_sequence`，附上唯一 `action_id` 后调用 `world.step(run, session, action)`。相同 ID 和相同提交可幂等重试，过期提交需重新观察。自定义技能可以通过 `from rebuttal.skills.registry import register` 注册；会话和数据库句柄始终由宿主管理。
