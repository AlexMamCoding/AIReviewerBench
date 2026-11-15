import argparse
import json
import sys
from pathlib import Path

import httpx

from aireviewarena.adapters.storage.filesystem import canonical, read_json


def parser():
    root = argparse.ArgumentParser(
        prog="ara", description="Blinded paired manuscript-review benchmark"
    )
    root.add_argument("--workspace", type=Path, default=Path("workspace"))
    commands = root.add_subparsers(dest="command", required=True)
    _paper_commands(commands)
    _run_commands(commands)
    demonstration = commands.add_parser("demo")
    demonstration.add_argument("--workspace", type=Path, default=argparse.SUPPRESS)
    return root


def _paper_commands(commands):
    reference = commands.add_parser("reference").add_subparsers(dest="action", required=True)
    sync = reference.add_parser("sync")
    sync.add_argument("--venue", required=True)
    sync.add_argument("--output", type=Path, required=True)
    sync.add_argument("--forum", action="append", default=[])
    ingest = commands.add_parser("ingest")
    ingest.add_argument("--paper-dir", type=Path, required=True)
    ingest.add_argument("--paper-id", required=True)
    ingest.add_argument("--main-tex", required=True)
    ingest.add_argument("--metadata", type=Path)
    variants = commands.add_parser("variants").add_subparsers(dest="action", required=True)
    for action in ("build", "validate", "annotate"):
        command = variants.add_parser(action)
        command.add_argument("--paper-id", required=True)
        if action == "build":
            command.add_argument("--config", type=Path, required=True)
        if action == "annotate":
            command.add_argument("--annotation-file", type=Path, required=True)


def _run_commands(commands):
    for name in ("preflight", "plan"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, required=True)
        if name == "plan":
            command.add_argument("--dry-run", action="store_true")
        else:
            command.add_argument("--paid-smoke", action="store_true")
    for name in ("probe", "run", "resume", "analyze", "export", "adjudicate"):
        command = commands.add_parser(name)
        command.add_argument("--run-id", required=True)
        if name == "resume":
            command.add_argument("--retry-unknown", action="store_true")
        if name == "export":
            command.add_argument("--profile", choices=["benchmark"], default="benchmark")
        if name == "adjudicate":
            command.add_argument("--annotation-file", type=Path, required=True)


def dispatch(args):
    from aireviewarena.adapters.reference_data.openreview import sync_reference
    from aireviewarena.application.analyze import analyze, annotate_detection
    from aireviewarena.application.demo import demo
    from aireviewarena.application.export import export_benchmark
    from aireviewarena.application.planning import plan
    from aireviewarena.application.preflight import preflight

    handlers = {
        "demo": lambda: demo(args.workspace),
        "reference": lambda: sync_reference(args.venue, args.output, args.forum),
        "ingest": lambda: _ingest(args),
        "variants": lambda: _variants(args),
        "probe": lambda: _execute(args),
        "run": lambda: _execute(args),
        "resume": lambda: _execute(args),
        "analyze": lambda: analyze(args.workspace, args.run_id),
        "adjudicate": lambda: annotate_detection(args.workspace, args.run_id, args.annotation_file),
        "export": lambda: export_benchmark(args.workspace, args.run_id),
        "plan": lambda: plan(args.workspace, args.config, args.dry_run),
        "preflight": lambda: preflight(args.workspace, args.config, args.paid_smoke),
    }
    return handlers[args.command]()


def _ingest(args):
    from aireviewarena.application.ingest import ingest

    metadata = read_json(args.metadata) if args.metadata else {}
    return ingest(args.workspace, args.paper_dir, args.paper_id, args.main_tex, metadata)


def _execute(args):
    from aireviewarena.application.execution import execute

    return execute(
        args.workspace,
        args.run_id,
        probe_only=args.command == "probe",
        retry_unknown=getattr(args, "retry_unknown", False),
    )


def _variants(args):
    from aireviewarena.adapters.config import load_config
    from aireviewarena.application.build_variants import annotate, build_variants, validate_variants

    if args.action == "build":
        return build_variants(args.workspace, args.paper_id, load_config(args.config))
    if args.action == "annotate":
        return annotate(args.workspace, args.paper_id, args.annotation_file)
    return validate_variants(args.workspace, args.paper_id)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        print(canonical(dispatch(args)))
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        httpx.HTTPError,
    ) as error:
        print(canonical({"error": str(error), "type": type(error).__name__}), file=sys.stderr)
        return 2
    return 0
