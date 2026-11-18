"""Year/paper/strategy selectors around the existing PDF construction engine."""

import argparse
import json
import sys
from pathlib import Path

from .catalog import catalog
from .cli import direct
from .common import Rejected, identifier, read, write
from .configuration import load_config
from .pipeline import progress, run
from .review_portal import render
from .strategies import HOME, strategies, strategy

DATASETS = HOME.parent


def frozen_file(path, value):
    if path.exists() and read(path) != value:
        raise Rejected(
            "SELECTION_CHANGED", f"{path}: input/config/strategy changed; use a new --run-id"
        )
    if not path.exists():
        write(path, value)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Dataset PDF pipeline: explicit year, paper and strategy; no reviewer scoring"
    )
    parser.add_argument("--dataset", default=str(DATASETS / "ICLR"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("strategies")
    for name in ("index", "run", "direct"):
        p = commands.add_parser(name)
        p.add_argument("--year", "--years", type=int, nargs="+", required=True)
        p.add_argument(
            "--papers", nargs="+", help="forum IDs, full paper IDs or available pinned arXiv IDs"
        )
        p.add_argument("--limit", type=int)
        p.add_argument("--main-tex", help="Explicit main for selected materialized source bundles")
        if name == "index":
            p.add_argument("--output", required=True)
        elif name == "direct":
            p.add_argument("--root", required=True)
        else:
            p.add_argument("--strategy", required=True, choices=[s["id"] for s in strategies()])
            p.add_argument("--run-id", required=True)
            p.add_argument("--config", default=str(HOME / "configs/dataset.deepseek.json"))
            p.add_argument("--subset", choices=["all", "assistant", "user"], default="all")
            p.add_argument("--max-new", type=int)
            p.add_argument("--execute-api", action="store_true")
            p.add_argument("--retry-unknown", action="store_true")
    for name in ("status", "review"):
        p = commands.add_parser(name)
        if name == "status":
            p.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    dataset = Path(args.dataset).resolve()
    try:
        if args.command == "strategies":
            result = strategies()
        elif args.command == "review":
            result = render(dataset.parent)
        elif args.command == "status":
            result = progress(dataset / "processed" / identifier(args.run_id))
            result["review"] = render(dataset.parent)
        else:
            manifest = catalog(
                dataset, args.year, args.papers, args.limit, args.main_tex, args.command != "direct"
            )
            if args.command == "index":
                write(args.output, manifest)
                from collections import Counter

                result = {
                    "papers": len(manifest["papers"]),
                    "availability": dict(
                        Counter(p["input_availability"] for p in manifest["papers"])
                    ),
                    "output": args.output,
                }
            elif args.command == "direct":
                result = direct(manifest, args.root)
            else:
                root = dataset / "processed" / identifier(args.run_id)
                spec = strategy(args.strategy)
                config = load_config(args.config)
                config.update(conditions=spec["conditions"], strategy=spec)
                config["editor"]["prompt_file"] = spec["prompt"]
                root.mkdir(parents=True, exist_ok=True)
                frozen_file(root / "input_manifest.json", manifest)
                frozen_file(root / "processing_config.json", config)
                assignment = {
                    "all": None,
                    "assistant": "assistant_test",
                    "user": "user_acceptance",
                }[args.subset]
                if assignment and not any(
                    i.get("assignment") == assignment for i in manifest["papers"]
                ):
                    raise Rejected(
                        "SUBSET_NOT_INDEXED",
                        "Use --papers/--limit for years without explicit assistant/user assignments",
                    )
                try:
                    result = run(
                        root,
                        manifest,
                        config,
                        args.execute_api,
                        args.retry_unknown,
                        max_new=args.max_new,
                        assignment=assignment,
                    )
                finally:
                    render(dataset.parent)
                result["review_html"] = str(dataset.parent / "index.html")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (Rejected, OSError, ValueError, KeyError) as exc:
        print(
            json.dumps(
                {"error": str(exc), "code": getattr(exc, "code", type(exc).__name__)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:
        print(
            "Interrupted. Repeat the same year/paper/strategy/run-id command to resume.",
            file=sys.stderr,
        )
        return 130
