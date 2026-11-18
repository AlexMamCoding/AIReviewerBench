import argparse
import json
import sys
from pathlib import Path

from .common import Rejected, identifier, jsonl, now, read, write
from .configuration import load_config
from .pipeline import approve, export, progress, run
from .quality import pdf_input


def index_dataset(dataset, output, source_only=True, limit=None, years=None):
    root = Path(dataset).resolve()
    papers = []
    for year in (
        list(map(str, years))
        if years
        else sorted(
            p.name for p in root.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 4
        )
    ):
        records = root / year / "papers.jsonl"
        if not records.exists():
            continue
        with records.open() as stream:
            for line in stream:
                if not line.strip():
                    continue
                row = json.loads(line)
                source = root / "arxiv" / year / "arxiv_doc" / row["forum_id"] / "source"
                bundle_path = (
                    root / "arxiv" / year / "metadata/bundles" / (row["forum_id"] + ".json")
                )
                if bundle_path.exists():
                    bundle = read(bundle_path)
                    if bundle["forum_id"] != row["forum_id"] or bundle["year"] != int(year):
                        raise Rejected("DATA_INDEX_BINDING_CHANGED", str(bundle_path))
                    papers.append(bundle)
                    continue
                if source_only and not source.is_dir():
                    continue
                item = {
                    "paper_id": identifier(f"iclr{year}_{row['forum_id']}"),
                    "year": int(year),
                    "original_pdf": str(root / year / row["files"]["pdf"]),
                    "reference_record": str(root / year / "records" / (row["forum_id"] + ".json")),
                }
                if source.is_dir():
                    item["source"] = str(source)
                papers.append(item)
    if limit is not None:
        papers = papers[:limit]
    manifest = {"schema_version": 1, "papers": papers}
    write(output, manifest)
    return {"papers": len(papers), "manifest": str(Path(output).resolve()), "network_used": False}


def direct(manifest, root, parser="pymupdf", scientist_root=None):
    root = Path(root).resolve()
    spec = {"manifest": manifest, "parser": parser, "scientist_root": scientist_root}
    receipt = root / "direct_run.json"
    if receipt.exists() and read(receipt) != spec:
        raise Rejected(
            "DIRECT_INPUT_CONFIG_CHANGED", "Use a new direct root when changing inputs/parser"
        )
    write(receipt, spec)
    rows, failures = [], []
    for item in manifest["papers"]:
        paper = identifier(item["paper_id"])
        try:
            parsed = pdf_input(
                item["original_pdf"], root / "inputs" / (paper + ".json"), parser, scientist_root
            )
            rows.append(
                {
                    "paper_id": paper,
                    "pdf": parsed["pdf"],
                    "pdf_sha256": parsed["pdf_sha256"],
                    "input": str(root / "inputs" / (paper + ".json")),
                    "parser": parser,
                    "reference_record": item.get("reference_record"),
                    "input_mode": parsed["input_mode"],
                }
            )
        except (Rejected, OSError, ValueError) as exc:
            failures.append(
                {
                    "paper_id": paper,
                    "code": getattr(exc, "code", type(exc).__name__),
                    "detail": str(exc),
                }
            )
    jsonl(root / "direct_pdf.jsonl", rows)
    jsonl(root / "failures.jsonl", failures)
    result = {
        "time": now(),
        "pdf_ready": len(rows),
        "failed": len(failures),
        "total": len(manifest["papers"]),
    }
    write(root / "summary.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Paired PDF processing; no data crawling or SQLite"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("index")
    p.add_argument("--dataset", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--all", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--years", type=int, nargs="+")
    p = commands.add_parser("direct")
    p.add_argument("--manifest", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--parser", choices=["pymupdf", "ai_scientist"], default="pymupdf")
    p.add_argument("--scientist-root")
    for name in ("run", "resume"):
        p = commands.add_parser(name)
        p.add_argument("--manifest", required=True)
        p.add_argument("--config", required=True)
        p.add_argument("--root", required=True)
        p.add_argument("--execute-api", action="store_true")
        p.add_argument("--retry-unknown", action="store_true")
        p.add_argument("--max-new", type=int)
        p.add_argument("--assignment", choices=["assistant_test", "user_acceptance"])
    for name in ("status", "export"):
        p = commands.add_parser(name)
        p.add_argument("--root", required=True)
    p = commands.add_parser("approve")
    p.add_argument("--root", required=True)
    p.add_argument("--paper", required=True)
    p.add_argument("--annotation", required=True)
    p = commands.add_parser("demo")
    p.add_argument("--root", required=True)
    p.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "index":
            result = index_dataset(args.dataset, args.output, not args.all, args.limit, args.years)
        elif args.command == "direct":
            result = direct(read(args.manifest), args.root, args.parser, args.scientist_root)
        elif args.command in ("run", "resume"):
            result = run(
                args.root,
                read(args.manifest),
                load_config(args.config),
                args.execute_api,
                args.retry_unknown,
                max_new=args.max_new,
                assignment=args.assignment,
            )
        elif args.command == "demo":
            from .demo import fixture

            root = Path(args.root).resolve()
            manifest = fixture(root / "demo_input")
            write(root / "demo_manifest.json", manifest)
            result = run(root / "run", manifest, load_config(args.config))
        elif args.command == "status":
            result = progress(args.root)
        elif args.command == "export":
            result = export(args.root)
        else:
            approve(args.root, args.paper, read(args.annotation))
            result = {"approval_saved": True}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (Rejected, OSError, ValueError, KeyError) as exc:
        print(
            json.dumps(
                {"code": getattr(exc, "code", type(exc).__name__), "error": str(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:
        print("Interrupted; resume with the same manifest/config/root.", file=sys.stderr)
        return 130
