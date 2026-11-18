"""Static title catalog and per-paper file indexes; works directly with file://."""

import html
import json
import os
from pathlib import Path
from urllib.parse import quote

from paperpipe.common import file_hash, identifier, now, read, write
from paperpipe.strategies import HOME, strategies

STYLE = """body{font:15px system-ui;margin:30px auto;padding:0 22px;max-width:1200px;line-height:1.65;color:#202b38}
a{color:#165ca2;text-decoration:none}a:hover{text-decoration:underline}table{border-collapse:collapse;width:100%;margin:16px 0}
th,td{border-bottom:1px solid #ddd;padding:11px;text-align:left;vertical-align:top}th{background:#f4f6f8}
details{border:1px solid #ddd;border-radius:6px;margin:14px 0;padding:12px}summary{cursor:pointer;font-weight:600}
small,.muted{color:#627083}code{word-break:break-all}input,select,button{font:inherit;padding:8px;margin:4px;border:1px solid #bbb;border-radius:4px}
input{min-width:280px}.files{display:flex;flex-wrap:wrap;gap:8px 20px;margin:10px 0}.files a{overflow-wrap:anywhere}
.bad{color:#a63520}.good{color:#286340}nav{margin-bottom:20px}.pager{display:flex;align-items:center;justify-content:space-between}
@media(max-width:700px){body{padding:0 12px}input{min-width:0;width:85%}.pager{display:block}}"""


def document(title, content):
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>'
        + html.escape(title)
        + "</title><style>"
        + STYLE
        + "</style>"
        + content
        + "</html>"
    )


def link(page, path, label):
    path = Path(path)
    if not path.exists():
        return ""
    href = quote(os.path.relpath(path.resolve(), page.parent), safe="/")
    return '<a href="' + href + '" target="_blank" rel="noopener">' + html.escape(label) + "</a>"


def files(page, pairs):
    return (
        '<div class="files">' + "".join(link(page, path, label) for path, label in pairs) + "</div>"
    )


def directory_files(folder, prefix=""):
    if not folder.is_dir():
        return []
    return [(p, prefix + p.name) for p in sorted(folder.iterdir()) if p.is_file()]


def render(directory):
    directory = Path(directory).resolve()
    pages = directory / "review/papers"
    pages.mkdir(parents=True, exist_ok=True)
    grouped, flat = {}, []
    runfiles = list((directory / "ICLR/processed").glob("*/run.json"))
    if directory == HOME.parent:
        runfiles += list((HOME / "workspaces").glob("*/run.json"))
    for runfile in sorted(runfiles):
        root, run = runfile.parent, read(runfile)
        frozen = run["spec"]
        spec = frozen["config"].get("strategy") or {
            "id": "LEGACY",
            "label": "历史处理记录",
            "prompt": frozen["config"]["editor"].get("prompt_file", "editor.txt"),
            "prompt_sha256": "",
        }
        prompt = root / "frozen_code/prompts" / spec["prompt"]
        effective_hash = file_hash(prompt) if prompt.is_file() else None
        for item in frozen["manifest"]["papers"]:
            paper_id = identifier(item["paper_id"])
            folder = root / "papers" / paper_id
            state = (
                read(folder / "state.json")
                if (folder / "state.json").exists()
                else {"status": "PENDING"}
            )
            variants = read(folder / "variants.json") if (folder / "variants.json").exists() else []
            hashes = {v["condition"]: v["pdf_sha256"] for v in variants if v.get("pdf_sha256")}
            template = root / "review_forms" / (paper_id + ".pending.json")
            if variants and not template.exists():
                write(
                    template,
                    {
                        "approved": None,
                        "profile": "exploratory_qc",
                        "reviewers": [],
                        "reason": "",
                        "strategy": spec,
                        "variant_hashes": hashes,
                        "checks": {
                            "source_pdf_equivalence": None,
                            "intervention_scope": None,
                            "numeric_dependencies": None,
                            "P_distinct_from_L": None,
                        },
                        "note": "Blank human form; not an approval.",
                    },
                )
            annotation = read(folder / "human.json") if (folder / "human.json").exists() else {}
            row = {
                "run_id": root.name,
                "paper_id": paper_id,
                "year": item.get("year"),
                "title": item.get("title", paper_id),
                "strategy": spec,
                "status": state["status"],
                "human_approved": bool(
                    annotation.get("approved") and annotation.get("variant_hashes") == hashes
                ),
                "reviewer_called": False,
            }
            flat.append(row)
            paper = grouped.setdefault(paper_id, {"item": item, "runs": []})
            paper["runs"].append(
                {
                    "row": row,
                    "root": root,
                    "folder": folder,
                    "state": state,
                    "variants": variants,
                    "template": template,
                    "prompt": prompt,
                    "effective_hash": effective_hash,
                    "created": run.get("created_at", ""),
                }
            )
    catalog = []
    for paper_id, paper in sorted(
        grouped.items(),
        key=lambda pair: (
            str(pair[1]["item"].get("year", "")),
            pair[1]["item"].get("title", pair[0]).casefold(),
        ),
    ):
        item = paper["item"]
        title, year = item.get("title", paper_id), item.get("year", "")
        page = pages / (paper_id + ".html")
        shared = [
            (item.get("original_pdf", ""), "下载原 PDF"),
            (item.get("reference_record", ""), "论文记录 / 官方评分"),
        ]
        if item.get("openreview_pdf") and item["openreview_pdf"] != item.get("original_pdf"):
            shared.append((item["openreview_pdf"], "OpenReview 参考 PDF"))
        if item.get("source"):
            source = Path(item["source"])
            shared.append((source, "原始 LaTeX / Overleaf 文件夹"))
            for name in ("source_archive", "source_manifest.json", "arxiv_metadata.json"):
                shared.append((source.parent / name, name))
        content = (
            '<nav><a href="../../index.html">← 论文标题索引</a> · <a href="../strategies.html">策略 Prompt 索引</a></nav><h1>'
            + html.escape(title)
            + "</h1><p>"
            + html.escape(str(year) + " · " + paper_id)
            + "</p><h2>原始材料</h2>"
        )
        content += files(page, [(p, label) for p, label in shared if p])
        content += '<p class="muted">以下按运行时间由新到旧列出。AUTO_PASS 为自动候选；原稿与重编译 V00 的科学对应性仍需审核。</p>'
        runs = sorted(paper["runs"], key=lambda r: (r["created"], r["root"].name), reverse=True)
        for index, run in enumerate(runs):
            row, root, folder = run["row"], run["root"], run["folder"]
            spec = row["strategy"]
            content += (
                "<details"
                + (" open" if index == 0 else "")
                + "><summary>"
                + html.escape(
                    spec["id"] + " " + spec["label"] + " · " + row["status"] + " · " + root.name
                )
                + "</summary>"
            )
            if run["state"].get("error"):
                content += '<p class="bad">' + html.escape(str(run["state"]["error"])) + "</p>"
            if row["status"] == "PENDING":
                content += "<p>此运行尚未处理该论文，原始材料仍可在上方查看。</p>"
            content += (
                "<h3>各条件 PDF 与检查</h3><table><tr><th>条件 / 状态</th><th>相关文件</th></tr>"
            )
            for v in run["variants"]:
                condition = v["condition"]
                vfolder = folder / "variants" / condition
                pairs = (
                    [(v["pdf"], condition + " PDF [" + v["status"] + "]")] if v.get("pdf") else []
                )
                pairs += directory_files(vfolder)
                pairs.append((vfolder / "source", "修改后完整源码目录"))
                content += (
                    "<tr><td>"
                    + html.escape(condition + " · " + v["status"])
                    + "</td><td>"
                    + files(page, pairs)
                    + "</td></tr>"
                )
            content += "</table><h3>基线、编辑计划与人工审核</h3>"
            related = directory_files(folder / "baseline", "基线 / ") + directory_files(
                folder / "edits", "编辑 / "
            )
            related += directory_files(folder)
            related += [
                (folder / "input", "本次原始源码快照"),
                (folder / "attempts", "API 请求与原始响应目录"),
                (run["template"], "待填写人工审核表"),
                (root / "progress.html", "本次运行进度"),
            ]
            content += files(page, related)
            content += "<details><summary>实际使用的 Prompt 与冻结信息</summary>" + files(
                page,
                [
                    (run["prompt"], "本次冻结 Prompt"),
                    (HOME / "prompts" / spec["prompt"], "当前可编辑 Prompt"),
                    (root / "run.json", "冻结运行清单"),
                    (root / "compiler_environment.json", "编译环境"),
                    (root / "processing_config.json", "策略配置"),
                ],
            )
            content += (
                "<p><small>模板 SHA256："
                + html.escape(spec.get("prompt_sha256", ""))
                + "<br>实际 Prompt SHA256："
                + html.escape(run["effective_hash"] or "")
                + "</small></p></details></details>"
            )
        page.write_text(document(title, content))
        valid = sum(r["row"]["status"] == "COMPLETE_AUTO_QC" for r in runs)
        pending = sum(r["row"]["status"] == "PENDING" for r in runs)
        strategy_ids = sorted({r["row"]["strategy"]["id"] for r in runs})
        catalog.append(
            {
                "title": title,
                "paper_id": paper_id,
                "year": year,
                "href": "review/papers/" + quote(paper_id) + ".html",
                "run_count": len(runs),
                "summary": f"{valid} 次自动通过 · {pending} 次待处理 · 共 {len(runs)} 次记录",
                "strategies": strategy_ids,
                "search": " ".join(
                    [title, paper_id, str(year), *strategy_ids, *(r["row"]["status"] for r in runs)]
                ).casefold(),
            }
        )
    strategy_page = directory / "review/strategies.html"
    strategy_rows = "".join(
        "<tr><td>"
        + html.escape(s["id"])
        + "</td><td>"
        + html.escape(s["label"])
        + "</td><td>"
        + html.escape(", ".join(s["conditions"]))
        + "</td><td>"
        + link(strategy_page, HOME / "prompts" / s["prompt"], s["prompt"])
        + "</td></tr>"
        for s in strategies()
    )
    strategy_page.write_text(
        document(
            "策略 Prompt 索引",
            '<nav><a href="../index.html">← 论文标题索引</a></nav><h1>策略 Prompt 索引</h1><p>修改 Prompt 后使用新 run-id。每篇详情中另有该次实际使用的冻结版本。</p><table><tr><th>编号</th><th>策略</th><th>条件</th><th>可编辑 txt</th></tr>'
            + strategy_rows
            + "</table>",
        )
    )
    data = json.dumps(catalog, ensure_ascii=False).replace("<", "\\u003c")
    front = '<h1>论文人工审核入口</h1><p>按论文标题查看全部相关文件；同一篇论文的各次运行和策略已合并到一个详情页。</p><nav><a href="review/strategies.html">策略 Prompt 索引</a></nav>'
    front += '<label>搜索 <input id="query" placeholder="论文标题 / ID / 策略 / 状态"></label><label>年份 <select id="year"><option value="">全部</option></select></label><label>每页 <select id="size"><option>25</option><option>50</option><option>100</option></select></label><p id="count" class="muted"></p><table><thead><tr><th>年份</th><th>论文标题</th><th>相关记录</th></tr></thead><tbody id="papers"></tbody></table><div class="pager"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div>'
    front += (
        '<script id="catalog" type="application/json">'
        + data
        + "</script><script>"
        + """
const catalog=JSON.parse(document.getElementById('catalog').textContent);
const q=document.getElementById('query'), y=document.getElementById('year'), size=document.getElementById('size');
let current=0;
for(const year of [...new Set(catalog.map(p=>String(p.year)))].sort().reverse()){const o=document.createElement('option');o.value=o.textContent=year;y.append(o)}
function draw(){
 const needle=q.value.trim().toLowerCase();
 const filtered=catalog.filter(p=>(!y.value||String(p.year)===y.value)&&p.search.includes(needle));
 const n=Number(size.value), pages=Math.max(1,Math.ceil(filtered.length/n));current=Math.min(current,pages-1);
 const body=document.getElementById('papers');body.replaceChildren();
 for(const p of filtered.slice(current*n,(current+1)*n)){
  const row=document.createElement('tr'),year=document.createElement('td'),title=document.createElement('td'),info=document.createElement('td');
  year.textContent=p.year;const a=document.createElement('a');a.href=p.href;a.textContent=p.title;title.append(a);
  const id=document.createElement('small');id.textContent=p.paper_id;title.append(document.createElement('br'),id);
  info.textContent=p.summary;row.append(year,title,info);body.append(row);
 }
 document.getElementById('count').textContent=`共 ${catalog.length} 篇论文，筛选结果 ${filtered.length} 篇`;
 document.getElementById('page').textContent=`第 ${current+1} / ${pages} 页`;
 document.getElementById('prev').disabled=current===0;document.getElementById('next').disabled=current>=pages-1;
}
for(const el of [q,y,size])el.addEventListener(el===q?'input':'change',()=>{current=0;draw()});
document.getElementById('prev').onclick=()=>{current--;draw()};document.getElementById('next').onclick=()=>{current++;draw()};draw();
"""
        + "</script><noscript><ul>"
        + "".join(
            '<li><a href="' + p["href"] + '">' + html.escape(p["title"]) + "</a></li>"
            for p in catalog
        )
        + "</ul></noscript>"
    )
    target = directory / "index.html"
    target.write_text(document("论文标题与文件索引", front))
    write(
        directory / "review_index.json",
        {"time": now(), "paper_count": len(catalog), "papers": flat, "catalog": catalog},
    )
    alias = directory / "ICLR/index.html"
    alias.parent.mkdir(exist_ok=True)
    alias.write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=../index.html"><a href="../index.html">打开论文标题索引</a>'
    )
    return {"html": str(target), "paper_count": len(catalog), "indexed_tasks": len(flat)}
