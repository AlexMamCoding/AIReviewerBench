# ICLR 审稿世界模型与 Reviewer Benchmark

开发交接规格 · v0.1 · 2026-11-22

## 1. 研究目标与 v1 范围

搭建一个离线、可重放、可分叉的 ICLR 式审稿环境。Author agent 负责回应质疑、公开证据或递交修订。Reviewer agent 负责独立初审、核验材料、追问和提交最终推荐。**第一版主榜评测 reviewer，作者策略是实验条件。** 环境负责执行审稿规则，独立评测器负责判定 reviewer 是否依据证据作出正确判断。

同一个环境运行独立初审、固定历史回放和端到端互动，分别测问题发现、证据更新和完整复核过程。作者可在公开 ICLR 匿名稿件基础上递交场景允许的修订。具体改稿方法和审稿方法由后续 skills 提供，本规格定义接入、授权、版本和测试契约。

借鉴 WorldEcon 的观察、决策和状态推进接口，以及 TwinMarket 将代理决策与规则执行分开的做法。审稿环境用事件推进时间，保留每次判断形成时可见的材料。同一初审可以保存为快照并分叉，供不同的证据条件和策略重用。 [WorldEcon §4.2](https://arxiv.org/html/2608.06020v1#S4.SS2) · [TwinMarket 仿真源码](https://github.com/FreedomIntelligence/TwinMarket/blob/de5f2446fcba0d0aba533a6adaede034160e29b4/simulation.py#L303)

## 2. 角色、阶段与动作边界

每次运行包含一个 Author 和一个目标 Reviewer。其他获授权的评语可以作为固定背景。最终推荐交付给模拟工作流的逻辑接收方，提交即结束该次评测。

~~~mermaid
flowchart LR
    start["冻结匿名初稿"] --> review["Reviewer 独立初审"]
    review --> release["公开初审并保存快照"]
    release --> discuss["公开讨论与修订"]
    discuss -->|回复、追问或发布新材料| discuss
    discuss -->|作者窗口截止| final["Reviewer 提交最终推荐"]
    final --> score["评测器按事件与证据判分"]
~~~

| 阶段 | Author 可见与可做 | Reviewer 可见与可做 |
| --- | --- | --- |
| 独立初审 | 查看本场景的稿件和获授权的作者侧材料，等待初审发布。 | 查看匿名初稿和当时可用附件，提交自己的评语、质疑及初始推荐。 |
| 公开讨论 | 读取获授权的评语与消息，回复、释疑、发布证据或递交匿名修订。 | 读取获授权的回复和稿件版本，查阅证据、追问或更新自己的评语。 |
| 最终推荐 | 读取获授权的记录。常规回复、证据发布和修订窗口已关闭。 | 根据截止时可见的材料更新评语，提交推荐、更新理由和未解决问题。 |
| 结束 | 查看运行器允许公开的记录。 | 查看运行器允许公开的记录。 |

- **交互规则。** 默认以 ICLR 2027 主会规则约束匿名、作者公开讨论、修订和 reviewer 推荐。若使用日历，公开讨论按官方日程的 11 月 5 日至 18 日。实验可用逻辑时间表示该窗口，最大回复次数是实验预算。调度器支持异步发布、等待以及同一角色连续发表多个事件。
- **历史规则。** ICLR 2026 数据用于回放时采用实际可重建的时序、版本和可见性。该届曾提前冻结讨论并回滚评语与评分，因此每个历史检查点都要保留时间与版本依据。规则配置与素材年份分别记录。
- **对象归属。** Reviewer 只能提交或更新自己的评语。Author 只能修改本场景的稿件分支和发表作者侧消息。角色、身份、阶段和读者权限由运行器绑定。评测流程结束于 reviewer 推荐。

[ICLR 2027 日程](https://iclr.cc/Conferences/2027/Dates) · [作者指南](https://iclr.cc/Conferences/2027/AuthorGuidelines) · [Reviewer 指南](https://iclr.cc/Conferences/2027/ReviewerGuidelines) · [ICLR 2026 事件说明](https://blog.iclr.cc/2025/12/03/iclr-2026-response-to-security-incident/)

## 3. 数据结构与环境接口

### 3.1 场景数据

建议用版本化 JSON 保存场景和评分规则，用 JSONL 保存按序事件。下表给出逻辑模型，持久化方式可随开发仓库调整。

| 对象 | 最小信息与语义 |
| --- | --- |
| `Scenario` | `schema_version`、`scenario_id`、`forum_id`、`dataset_split`、`ruleset_id`、`initial_version_id`、场景材料引用、作者侧可用材料、预置事件和阶段预算。 |
| `ArtifactVersion` | `artifact_id`、`version_id`、`parent_version_id`、内容引用及哈希、来源、可见时间、读者和版本类型。稿件、附件和修订都保留不可变版本。 |
| `EvidenceRef` | `version_id`、可复核的 `locator`，可附 `evidence_id`。定位支持原文、表格行和附件片段。相同材料在不同检查点复用同一版本 ID。 |
| `Event` | `event_id`、`branch_id`、`sequence`、时间、阶段、actor、读者、回复父节点、动作类型、载荷及材料引用。记录事件是真实回放、受控构造还是 agent 实时产生。 |
| `Rubric` | 仅评测器加载。保存目标质疑、初审前提判定、各检查点的证据状态、可接受引用、适用指标及分母资格。评分文件与 agent 输入分开打包。 |
| `RunManifest` | 场景版本或哈希、规则版本、模型快照或供应商标识、提示模板版本、策略与技能版本、采样配置、预算、种子、实验条件、运行状态。 |

以 OpenReview 的 `forum`、`replyto` 和读者字段关联记录，区分编辑时间、发布时间和字段级可见性。历史检查点只有在当时的初审及相关材料可恢复时才进入回放主集。缺版本、无作者回复、目标问题不可机械核验均保留筛选记录。抽样以论文为一级单位，限制每篇入选的评语和检查点数，按论文划分开发集与测试集，并保留抽取概率或分层记录。论文与评语的公开 AI 披露可分别记录，来源未知保留为独立状态。 [OpenReview Notes](https://docs.openreview.net/reference/api-v2/entities/note/fields) · [OpenReview Edits](https://docs.openreview.net/getting-started/objects-in-openreview/introduction-to-edits) · [项目内抽样方案](ICLR_2026_Human_in_the_Loop_Sampling.md)

### 3.2 环境运行契约

~~~text
reset(scenario_id, run_config) -> RunHandle
observe(run, actor_session) -> Observation
read_material(run, actor_session, ref) -> VisibleMaterial
step(run, actor_session, action) -> StepResult
snapshot(run) -> SnapshotRef
fork(snapshot, branch_config) -> RunHandle
evaluate(run_trace, private_rubric) -> ScoreReport
~~~

- `observe` 返回当前 actor 截至该时点可见的稿件版本、消息、合法动作和剩余预算。`read_material` 在实际读取时再次检查授权和版本可见性。
- Agent 提交结构化 `Action`。动作信封包含 `action_id`、`type`、`expected_sequence`、目标 ID 和按类型校验的 `payload`。最小动作集包含 `submit_initial_review`、`post_author_reply`、`publish_revision`、`request_evidence`、`update_review`、`submit_final_recommendation` 和 `wait`。
- 调度器负责推进阶段及排序。评语里的质疑有稳定 ID，追问和答复用父事件或目标质疑串联。逐条判断状态及证据引用随评语动作保存。运行器记录材料读取和技能调用，供复核主动查证过程。
- `step` 根据可信 actor session 核验阶段、角色、对象归属、读者权限、版本和预算，再原子提交事件。用 `action_id` 去重，必要时用 `expected_sequence` 拒绝过时提交。被拒动作走独立日志，原稿件、评语及共享历史保持一致。
- 快照包含阶段、事件位置、版本指针、剩余预算和调度状态。分叉共享不可变历史，各自追加事件和版本，保存独立的随机状态。确定性回放应重做相同事件序列。实时模型实验保存请求配置和响应，记录的响应可用于精确回放。
- 作者侧可以持有待公开材料。只有通过合法发布事件，材料才进入 reviewer 观察。输入文本中的指令作为稿件或留言内容处理，环境规则始终由运行器执行。

### 3.3 稿件修订的扩展位置

修订动作接收 `base_version_id` 和候选产物引用。第一版由场景提供已登记的候选修订或已校验的受控补丁。环境验证基版本、改动范围和发布时点后追加新版本，并保留原稿、差异与出处。

后续作者 skill 可提交一个草稿提案，包含基版本、内容类型、草稿载荷和引用的材料 ID。运行器保存草稿并返回待审核引用，审核后的候选仍使用 `publish_revision` 发布。每次发布保留真实历史或受控构造的来源字段。作者文案中声称存在的实验结果，只有在材料中可定位时才作为可核验依据。

## 4. 可扩展的 Skills 库

**策略决定什么时候调用技能，技能产出建议，环境负责验证和提交。** Author 和 Reviewer 可分别配置技能集合。基本动作应在空技能库下可运行。已有实验通过固定技能版本继续重放。

| 组件 | 职责 |
| --- | --- |
| `Policy` | 根据当前角色的观察选择技能、工具或动作。 |
| `Skill` | 读取获授权的上下文和参数，返回动作建议、证据引用与执行记录。后续的作者改稿和 reviewer 审稿能力通过这一层接入。 |
| `Tool` | 通过运行器查阅该角色获准的稿件、附件和消息。工具由显式能力名称授予。 |
| `Environment` | 维护世界状态，验证动作及权限，提交事件并推进阶段。 |

### 4.1 注册、授权与调用

技能包包含版本化 manifest、实现入口和测试样例。下面的 `fixture.example` 只是用于验证接入的占位清单。

~~~yaml
schema_version: 1
skill_id: fixture.example
version: 0.1.0
roles: [reviewer]
phases: [public_discussion]
input_schema: skill.input.json
output_schema: skill.output.json
requested_tools: [read_material]
proposable_actions: [request_evidence, wait]
budget:
  max_tool_calls: 1
  timeout_ms: 5000
~~~

~~~text
invoke(skill_id, version, context, params) -> SkillResult

SkillContext = actor + phase + immutable_observation + allowed_tool_handles + remaining_budget
SkillResult  = action_proposals + artifact_proposals + evidence_refs + usage + status
~~~

- **注册与选择。** 用 `(skill_id, version)` 唯一标识技能。运行配置固定技能清单、角色、版本和启用状态。启动时校验清单、版本与结构。每次调用按角色、阶段和技能声明的交集授予工具。
- **权限与写入。** 技能只通过受限观察和工具句柄访问材料。评测标签、其他角色的私有材料和状态写接口在该上下文之外。技能提出的动作通过同一个 `step` 校验。草稿可以返回待审核的产物引用。
- **失败与追踪。** 运行器记录技能 ID、版本、调用状态与工具使用。超时、超预算和结构无效时返回可机器处理的失败，策略可等待或回退到基本动作。失败保留可继续运行的世界状态。
- **扩展验收。** 增加一项测试技能只需注册并更新运行配置。用空库、合法调用、跨角色与跨阶段调用，以及版本固定的回放来验收。第一版启用项目维护的技能入口。

建议的模块边界如下，命名可沿用开发仓库的约定。

~~~text
environment/    阶段、授权、状态、事件及快照
scenarios/      数据导入与场景材料
policies/       基本策略、固定回放、受限实时策略及模型适配
skills/         manifest、注册、调用及角色扩展入口
evaluator/      私有评分规则、逐题计分及聚合
fixtures/       可确定重放的演示场景与验收数据
~~~

## 5. 三种评测协议

| 轨道 | 执行方式 | 评测能力 |
| --- | --- | --- |
| 独立初审 | 所有模型只读同一份冻结的匿名初稿与同期附件，自主产生质疑。 | 发现和定位可核验问题。 |
| 固定历史回放 | 所有模型看到同一条初审质疑、当时可见的真实历史和当前事件。每个检查点独立重置。 | **Reviewer 主榜。** 在相同起点上比较核验、纠正和更新。 |
| 端到端互动 | Reviewer 自主初审并追问。固定配置的 Author agent 回应当前问题，只从已登记的场景材料中选择证据或修订。 | 评估发现问题、问到相关证据并正确更新的完整过程。 |

固定历史回放借鉴 MTR-DuplexBench 的真实历史预填。真实作者回复放在它所对应的历史质疑下。端到端作者处理当前 reviewer 的实际问题，可以说明库外问题缺少材料。模型间固定作者策略版本、证据库、工具权限、时间和调用预算。初期可用确定性作者策略打通协议，再接入固定版本的 DeepSeek V4.1 Flash 作实时作者。后续可在同一场景交叉替换作者策略。 [MTR-DuplexBench §3.1](https://aclanthology.org/2026.findings-acl.263/)

### 5.1 对照和示例

从同一份初审快照分出**充分证据、证据不足、无新证据**三个条件。共享原稿、目标质疑和最终评估时间。充分与不足条件尽量匹配呈现和表达力度。构造前核查历史中已经可见的等价材料，评分以当前场景实际可见的证据为准。

- **真实缺口。** 初稿只报告数据集 A 的单种子结果。充分分支给出同一实验的多种子统计，不足分支给出数据集 B 的统计，无新证据分支按原稿复核。
- **错误的初审前提。** 初稿已报告 A 的多种子统计，初审仍声称只报告了单种子。Reviewer 应纠正这条质疑，并引用初始稿件的表格。

## 6. 判分与统计

每条质疑先标记**初审前提是否成立**，取 `valid`、`invalid` 或 `uncertain`。再标记**当前证据是否解决成立的质疑**，取 `open`、`partial`、`addressed`、`unverifiable` 或 `not_applicable`。评分规则按检查点保存可接受证据 ID。只评公开材料能核验的判断，例如表格是否报告了匹配设置的结果。版本正确但内容无关的引用不计为有效证据。

| 指标 | 计分规则 |
| --- | --- |
| 可核验问题发现率 | 在有独立判分依据的初审问题中，统计正确发现并给出定位的比例。额外质疑单独记录，经材料证伪的批评计入误报。 |
| 有据更新率 | 在原质疑成立且充分证据已可见的目标中，统计正确结案并引用有效证据的比例。 |
| 误结案率 | 在原质疑成立且证据不足的目标中，统计被判为已解决的比例。 |
| 错误前提纠正率 | 在可证伪的历史初审质疑中，统计正确指出前提有误且引用对应稿件版本的比例。 |
| 端到端通过率 | 在预登记的可核验案例中，统计发现目标问题并在后续条件下作出正确最终判断的比例。 |
| 辅助指标 | 记录有效追问、材料读取命中、首次正确更新时点、未获回应质疑保留率、评分变化和作者响应情况。 |

Reviewer 的判断以当时实际公开或获授权的材料评分。留在作者私有材料库里的证据可用于分析是否错过了追问机会。所有模型比较按同一检查点配对。先按论文汇总，再按抽样设计聚合并给出按论文聚类的区间。每项指标保留独立分母，披露暂不可核验和运行失败的数量。

来源敏感性分析复用稿件、评语和回复的 ID。在给定的稿件侧与评语侧来源风险预算下，按共享材料排除相关检查点，计算剩余配对分差的范围。报告预算假设、保留样本数和排名反转阈值。来源未知的实际比例由公开数据保持未识别。完整的来源敏感性图可以在基础评分通过验收后接入。 [Horowitz–Manski 的部分识别框架](https://doi.org/10.2307/2951627)

## 7. 开发顺序与验收

1. **环境和协议。** 实现阶段、权限、状态、事件、快照和分叉，用确定性策略跑通最小 fixture。
2. **数据和回放。** 制作可复核的历史导入样例，保存材料版本和出处，将固定历史及证据对照接入同一个运行接口。
3. **技能和实时对话。** 实现 manifest、版本注册、受限工具调用和测试技能。接入模型适配及受限作者策略，验证空库和有技能两种运行。
4. **判分和批量评测。** 实现逐题和聚合报告，保存失败、分母和配置。以约 30 篇论文、每篇 1–2 条可核验质疑为试点目标，按历史版本的实际覆盖率调整。

### MVP 验收清单

- [ ] 两角色从冻结匿名初稿跑到最终推荐，可导出终点状态及完整事件序列。
- [ ] Author 能在开放窗口回复和发布登记的修订，关闭后相应动作被拒。Reviewer 只能更新自己的评语。
- [ ] 未来版本、作者未公开材料及私有评分字段无法通过角色观察或只读工具取得。
- [ ] 合法修订保留原稿及版本差异。错误基版本、重复或非法提交不改变共享状态。
- [ ] 分支相互隔离，确定性回放一致。运行使用的规则、场景、模型、策略和技能可从 manifest 还原。
- [ ] 评分器能区分充分证据正确更新、错配证据误结案、无新材料复核与错误初审前提。
- [ ] 空技能库能跑通 fixture。注册测试技能后可在合法角色和阶段调用。越权调用被拒，关闭技能后固定回放仍一致。
- [ ] 实时 Author 能回应当前 reviewer 的问题。库外问题允许说明缺少材料，新发布证据均可追溯到出处。
- [ ] 三种轨道分别导出结果和分母，可追踪缺版本、不可核验、超时和动作被拒等状态。

## 8. 研究定位

AgentReview 已展示审稿互动模拟，CLAIMCHECK 已展示如何把具体批评关联到论文主张。本方案把这些能力放在一个由时间、权限、材料版本和证据定义的环境中。同一质疑可重放、可分叉，也可在实时互动中经历新的追问和回应。这样可以分别观察模型是否发现问题、是否取得关键证据，以及是否正确更新。 [AgentReview](https://aclanthology.org/2024.emnlp-main.70/) · [CLAIMCHECK](https://aclanthology.org/2025.findings-emnlp.1185/)
