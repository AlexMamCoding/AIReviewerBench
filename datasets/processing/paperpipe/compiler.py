"""Actual isolated compilers. No simulated PDF or host compiler fallback."""

import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from .common import Rejected, canonical, digest, file_hash, now, read, tree_hash, write


def trusted_environment_hash(root):
    """Trusted runtime symlinks are normal; manuscript symlinks remain forbidden."""
    root = Path(root)
    entries = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            entries.append(
                {
                    "path": str(path.relative_to(root)),
                    "link": os.readlink(path),
                    "resolved_sha256": file_hash(path) if path.is_file() else None,
                }
            )
        elif path.is_file() and path.suffix not in (".lock", ".tmp"):
            entries.append({"path": str(path.relative_to(root)), "sha256": file_hash(path)})
    return digest(canonical(entries))


def environment(config):
    backend = config["backend"]
    if backend == "docker":
        image = config["image"]
        if not re.fullmatch(r"[A-Za-z0-9./:_-]+@sha256:[a-f0-9]{64}", image):
            raise Rejected("UNPINNED_IMAGE", "Use an immutable image@sha256 digest")
        if not shutil.which("docker"):
            raise Rejected("COMPILER_UNAVAILABLE", "Docker not installed")
        if os.getuid() == 0:
            raise Rejected("ROOT_BUILD_FORBIDDEN", "Run compilation as non-root")
        result = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, timeout=20, check=True
        )
        identity = __import__("json").loads(result.stdout)[0]
        if image not in identity.get("RepoDigests", []):
            raise Rejected("IMAGE_DIGEST_MISMATCH", image)
        return {"backend": backend, "image": image, "image_id": identity["Id"]}
    if backend == "bwrap":
        runtime, cache = Path(config["runtime"]).resolve(), Path(config["cache"]).resolve()
        if (
            not shutil.which("bwrap")
            or not shutil.which("prlimit")
            or not (runtime / "bin/tectonic").is_file()
            or not cache.is_dir()
        ):
            raise Rejected("COMPILER_UNAVAILABLE", "bwrap/prlimit/Tectonic runtime/cache required")
        return {
            "backend": backend,
            "runtime": str(runtime),
            "cache": str(cache),
            "engine_sha256": file_hash(runtime / "bin/tectonic"),
            "runtime_tree_hash": trusted_environment_hash(runtime),
            "cache_tree_hash": trusted_environment_hash(cache),
            "host_system_mounts": ["/usr", "/lib", "/lib64", "/etc/fonts", "/etc/ld.so.cache"],
            "limitation": "Host system libraries are read-only mounts; Docker is preferred for cross-host reproduction.",
        }
    raise Rejected("INVALID_BACKEND", "Only docker or explicit bwrap isolation are supported")


def command(config, identity, scratch, source, main, engine, name):
    scratch, source = Path(scratch).resolve(), Path(source).resolve()
    limits = config["limits"]
    if identity["backend"] == "docker":
        if engine not in ("pdflatex", "xelatex", "lualatex"):
            raise Rejected("INVALID_ENGINE", engine)
        if any("," in str(p) for p in (scratch, source)):
            raise Rejected("UNSAFE_MOUNT_PATH", "Comma in bind mount path")
        script = (
            "set -eu; mkdir -p /work/source /work/build /work/home; "
            "cp -R /source/. /work/source/; cd /work/source; "
            'case "$2" in pdflatex) mode=-pdf;; xelatex) mode=-xelatex;; lualatex) mode=-lualatex;; esac; '
            'latexmk -norc "$mode" -no-shell-escape -interaction=nonstopmode -halt-on-error '
            '-outdir=/work/build -- "$1"'
        )
        return [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=128",
            "--cpus=1",
            "--memory=" + str(limits["memory_mb"]) + "m",
            "--memory-swap=" + str(limits["memory_mb"]) + "m",
            "--ulimit",
            f"cpu={limits['cpu_seconds']}:{limits['cpu_seconds']}",
            "--ulimit",
            f"fsize={limits['file_mb'] * 1024**2}:{limits['file_mb'] * 1024**2}",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=256m",
            "--env",
            "HOME=/work/home",
            "--env",
            "TEXMFOUTPUT=/work/build",
            "--mount",
            f"type=bind,src={source},dst=/source,readonly",
            "--mount",
            f"type=bind,src={scratch},dst=/work",
            "--entrypoint",
            "/bin/sh",
            identity["image"],
            "-c",
            script,
            "paperpipe",
            main,
            engine,
        ]
    if engine != "tectonic":
        raise Rejected("INVALID_ENGINE", "bwrap backend currently supports Tectonic only")
    cmd = [
        "prlimit",
        f"--as={limits['memory_mb'] * 1024**2}",
        f"--cpu={limits['cpu_seconds']}",
        f"--fsize={limits['file_mb'] * 1024**2}",
        "--nofile=256",
        "--core=0",
        "--",
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--setenv",
        "PATH",
        "/runtime/bin:/usr/bin",
        "--setenv",
        "HOME",
        "/tmp/home",
        "--setenv",
        "XDG_CACHE_HOME",
        "/cache",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "FONTCONFIG_FILE",
        "/etc/fonts/fonts.conf",
        "--setenv",
        "FONTCONFIG_PATH",
        "/etc/fonts",
        "--ro-bind",
        identity["runtime"],
        "/runtime",
        "--ro-bind",
        identity["cache"],
        "/cache/tectonic",
        "--ro-bind",
        str(source),
        "/source",
        "--bind",
        str(scratch),
        "/work",
        "--tmpfs",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
    ]
    for path in identity["host_system_mounts"]:
        if Path(path).exists():
            cmd += ["--ro-bind", path, path]
    return cmd + [
        "--chdir",
        "/work/source",
        "/runtime/bin/tectonic",
        "--untrusted",
        "--only-cached",
        "--keep-logs",
        "--outdir",
        "/work/build",
        "/work/source/" + main,
    ]


def build(source, output, main, engine, config, identity):
    source, output = Path(source), Path(output)
    source_hash = tree_hash(source)
    spec = {
        "source_hash": source_hash,
        "main": main,
        "engine": engine,
        "environment": identity,
        "limits": config["limits"],
        "network": False,
        "shell_escape": False,
        "revision": 1,
    }
    receipt = output / "build.json"
    if receipt.exists():
        prior = read(receipt)
        if prior["spec"] != spec:
            raise Rejected("BUILD_CONFIG_CHANGED", "Use a new run for changed inputs/environment")
        if prior["status"] == "COMPILED" and (
            not (output / "paper.pdf").is_file()
            or file_hash(output / "paper.pdf") != prior["pdf_sha256"]
        ):
            raise Rejected("CACHED_ARTIFACT_CHANGED", str(output))
        return prior
    output.mkdir(parents=True, exist_ok=True)
    import uuid

    name = "paperpipe-" + uuid.uuid4().hex
    timed_out = False
    started = now()
    with tempfile.TemporaryDirectory(prefix="paperpipe-build-") as temp:
        scratch = Path(temp)
        shutil.copytree(source, scratch / "source")
        (scratch / "build").mkdir()
        args = command(config, identity, scratch, source, main, engine, name)
        with (output / "build.log").open("wb") as log:
            proc = subprocess.Popen(
                args, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
            )
            try:
                proc.wait(timeout=config["limits"]["timeout_seconds"])
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            except BaseException:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise
            finally:
                if identity["backend"] == "docker":
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
        pdf = scratch / "build" / (Path(main).stem + ".pdf")
        result = {
            "spec": spec,
            "status": "COMPILED" if proc.returncode == 0 and pdf.is_file() else "COMPILE_FAILED",
            "started_at": started,
            "finished_at": now(),
            "returncode": proc.returncode,
            "timeout": timed_out,
            "log": str((output / "build.log").resolve()),
        }
        if result["status"] == "COMPILED":
            shutil.copyfile(pdf, output / "paper.pdf")
            result.update(
                pdf=str((output / "paper.pdf").resolve()),
                pdf_sha256=file_hash(output / "paper.pdf"),
            )
    if tree_hash(source) != source_hash:
        raise Rejected("INPUT_CHANGED_DURING_BUILD", str(source))
    write(receipt, result)
    return result
