"""Prime trusted bundle files only; manuscripts always compile offline."""

import argparse
import os
import re
import subprocess
from pathlib import Path

from paperpipe.common import canonical, digest, now, read, write
from paperpipe.compiler import build, environment
from paperpipe.configuration import load_config


def missing(log):
    names = re.findall(r"File [`']([^`'\n]+)['`] not found", log)
    names += re.findall(r"find this font: ([A-Za-z0-9_.-]+)", log)
    names += re.findall(r"Could not read encoding file: ([A-Za-z0-9_.-]+)", log)
    names += re.findall(r'failed to open input file "([A-Za-z0-9_.-]+)"', log)
    names += [
        s + ".tfm" for s in re.findall(r"=\s*([A-Za-z0-9_.-]+) at [0-9.]+pt not loadable", log)
    ]
    names += ["tikzlibrary" + s + ".code.tex" for s in re.findall(r"tikz library '([^']+)'", log)]
    if "Unknown option 'english'" in log:
        names.append("english.ldf")
    return sorted({n for n in names if re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", n)})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--assignment", choices=["all", "assistant_test", "user_acceptance"], default="all"
    )
    p.add_argument("--manifest", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--output", required=True)
    args = p.parse_args()
    config = load_config(args.config)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    attempted = set()
    rows = []
    for item in read(args.manifest)["papers"]:
        if args.assignment != "all" and item.get("assignment") != args.assignment:
            continue
        for iteration in range(20):
            identity = environment(config["compiler"])
            key = digest(canonical(identity))[:16]
            result = build(
                item["source"],
                out / item["paper_id"] / key,
                item["main"],
                "tectonic",
                config["compiler"],
                identity,
            )
            print(item["paper_id"], iteration, result["status"], flush=True)
            if result["status"] == "COMPILED":
                break
            log = Path(result["log"]).read_text(errors="replace")
            names = [n for n in missing(log) if n not in attempted]
            if not names:
                print(log[-1800:], flush=True)
                break
            for name in names:
                attempted.add(name)
                env = dict(os.environ, XDG_CACHE_HOME=str(Path(config["compiler"]["cache"]).parent))
                proc = subprocess.run(
                    [
                        str(Path(config["compiler"]["runtime"]) / "bin/tectonic"),
                        "-X",
                        "bundle",
                        "cat",
                        name,
                    ],
                    env=env,
                    capture_output=True,
                    timeout=50,
                )
                rows.append(
                    {
                        "time": now(),
                        "name": name,
                        "returncode": proc.returncode,
                        "bytes": len(proc.stdout),
                        "sha256": digest(proc.stdout),
                        "error": proc.stderr.decode(errors="replace")[-500:],
                    }
                )
                write(out / "trusted_downloads.json", rows)
                print("TRUSTED_BUNDLE", name, proc.returncode, len(proc.stdout), flush=True)
        write(out / (item["paper_id"] + ".json"), result)


if __name__ == "__main__":
    main()
