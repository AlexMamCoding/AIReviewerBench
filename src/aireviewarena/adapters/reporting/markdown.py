from urllib.parse import quote


def render_report(report):
    if report.get("output_focus") == "scores":
        return _render_scores(report)
    lines = ["# AIReviewArena 配对实验报告", "", f"Run: `{report['run_id']}`", ""]
    if report["fixture"]:
        lines += ["**离线合成 fixture：用于验证软件，不代表真实模型或论文的实验结论。**", ""]
    lines += [
        "统计单位：基础论文；仅使用比较所需条件均完成预定重复的论文。",
        "",
        "| 比较 | 论文数 | 均值差 | 95% cluster bootstrap CI |",
        "|---|---:|---:|---|",
    ]
    for name, effect in report["effects"].items():
        lines.append(f"| {name} | {effect['n_papers']} | {effect['estimate']} | {effect['ci95']} |")
    lines += [
        "",
        "## 问题检出",
        "",
        f"标注状态：{report['detection']['status']}。未标注项不填零。",
        "",
        "## 执行与缺失",
        "",
        f"任务状态：`{report['task_statuses']}`",
        f"尝试数：{report['resources']['attempt_count']}；"
        f"未知费用尝试数：{report['resources']['unknown_cost_attempts']}。",
        "",
        "## 限制",
        "",
    ]
    lines.extend(f"- {limitation}" for limitation in report["limitations"])
    lines.extend(_packaging_note(report))
    return "\n".join(lines) + "\n"


def _render_scores(report):
    lines = ["# AIReviewArena 首轮评分报告", "", f"Run: `{report['run_id']}`", ""]
    if report.get("provider_model"):
        lines += [
            f"模型：`{report['provider_model']}`；文档版本：`{report['model_snapshot']}`；"
            f"输入：`{report['input_mode']}`；每篇原始图片数：`{report['visual_images_by_paper']}`。",
            "",
        ]
    if report["fixture"]:
        lines += ["**离线合成 fixture：用于验证软件，不代表真实模型或论文的实验结论。**", ""]
    lines += [
        "| 论文 | 条件 | 重复评分 | 完成数/预定数 | 完整 | 均值 | 样本标准差 | "
        "Δ vs V00 | 官方原文评分向量（仅V00） | 官方原文均值 | Δ vs 官方原文（描述性） |",
        "|---|---|---|---:|---|---:|---:|---:|---|---:|---:|",
    ]
    for paper, conditions in report["score_conditions"].items():
        reference = report["official_ground_truth"][paper]
        for condition, result in conditions.items():
            cells = [
                paper,
                condition,
                _score_vector(result["scores"]),
                f"{result['count']}/{result['expected_count']}",
                "complete" if result["complete"] else "incomplete",
                _number(result["mean"]),
                _number(result["sample_std_dev"]),
                _number(result["delta_vs_v00"]),
                _score_vector(reference["ratings"]),
                _number(reference["mean"]),
                _number(result["descriptive_delta_vs_official_original"]),
            ]
            lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    lines += [
        "",
        "评分均值与差值仅作描述性比较；不完整条件的均值仅来自已观察评分。"
        "样本标准差使用 n−1 分母，少于两次评分时未定义；"
        "Δ vs V00 仅在该条件和 V00 均完成预定重复时计算。",
        "",
        "官方评分仅适用于原始 V00，改写版本没有官方 ground truth。"
        "表中改写版本与官方原文均值的差值仅用于描述性并列比较。"
        "version_match=unverified 仍展示官方评分，但排除严格校准。",
        "",
        "## 官方原文评分来源",
        "",
        "| 论文 | 标题 | Forum | 快照 | version_match | 严格校准资格 | 官方来源 |",
        "|---|---|---|---|---|---|---|",
    ]
    for paper, reference in report["official_ground_truth"].items():
        cells = [
            paper,
            reference["title"],
            reference["forum_id"],
            reference["snapshot"],
            reference["version_match"],
            reference["strict_calibration_eligible"],
            _source_link(reference["source_url"]),
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    lines += _packaging_note(report)
    lines += _score_execution(report)
    lines += [
        "",
        "## 延后分析",
        "",
        f"评审意见与问题检出：{report['detection']['status']}。首轮不要求意见标注或裁决。",
        f"推断检验与多重比较：{report['multiple_comparisons']['status']}。",
        "",
        "## 限制",
        "",
    ]
    lines.extend(f"- {limitation}" for limitation in report["limitations"])
    return "\n".join(lines) + "\n"


def _number(value):
    return "—" if value is None else f"{float(value):.4f}".rstrip("0").rstrip(".")


def _score_vector(values):
    return "[" + ", ".join(_number(v) for v in values) + "]"


def _cell(value):
    return "—" if value is None else str(value).replace("|", "\\|").replace("\n", " ")


def _source_link(source):
    if source and source.startswith(("https://", "http://")):
        return "[官方评分](<" + quote(source, safe=":/?=&%#") + ">)"
    return source


def _packaging_note(report):
    if report.get("packaging_policy") != "synthetic_evidence":
        return []
    return [
        "",
        "P 干预加入虚构证据；它不是纯粹的篇幅或措辞变化。"
        "P 条件的评分差异不能解释为内容保持不变的包装效应，也不能归因于原作者。",
        "",
    ]


def _score_execution(report):
    lines = [
        "",
        "## 执行与缺失",
        "",
        f"任务状态：`{report['task_statuses']}`",
        f"尝试数：{report['resources']['attempt_count']}；"
        f"未知费用尝试数：{report['resources']['unknown_cost_attempts']}。",
        "",
        "| 论文 | 条件 | 重复编号（从0开始） | 状态 | 原因 |",
        "|---|---|---:|---|---|",
    ]
    missing: list[list[object]] = []
    for paper, conditions in report["score_conditions"].items():
        for condition, result in conditions.items():
            missing.extend(
                [paper, condition, r["replicate"], r["status"], r["reason"]]
                for r in result["replicates"]
                if r["status"] != "succeeded"
            )
    missing.extend(
        [r["paper_id"], "title_probe", r["replicate"], r["status"], r["reason"]]
        for r in report["missing"]
        if r["condition"] is None
    )
    lines.extend("| " + " | ".join(_cell(c) for c in row) + " |" for row in missing)
    if not missing:
        lines += ["| — | — | — | 无缺失任务 | — |"]
    return lines
