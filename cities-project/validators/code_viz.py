#!/usr/bin/env python3
"""Validator: a work is a Python script that draws a 256x256 greyscale image.

The work is a script. Running it must produce `out/art.npz`, relative to its own
working directory, holding exactly one 256x256 array of floats. The arrays are
handed over on disk rather than on stdout, so the script's stdout is free for
anything and a script that writes nothing simply fails.

Checks run in order and stop at the first failure, cheapest first:

    1. the line cap          — no subprocess needed
    2. the script runs       — inside a bubblewrap sandbox, under a timeout
    3. out/art.npz exists    — and is a readable npz
    4. exactly one array     — 256x256, floating dtype, all finite

With --render the array is also written beside the work as a greyscale PNG
(w0007.py -> w0007.png), so judging and drawing happen on one execution.

Validator contract (see city.py):
    argv[-1] is the path to the committed work.
    exit 0        -> valid
    exit non-zero -> invalid, reason on stderr

Usage:
    python code_viz.py --max-lines 100 --render path/to/w0001.py
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ART_PATH = Path("out") / "art.npz"
SIZE = 256


def sandbox_cmd(scratch: Path, script: str) -> list[str]:
    """The command that runs the work, sandboxed if bubblewrap is available.

    The recipe is deliberately narrow: no network, no /proc (which is not
    permitted unprivileged here), and nothing of the host visible but the
    read-only system directories and the interpreter the validator itself is
    running — the venv holding numpy, plus the base install behind it. The City
    the work is being judged for is not among them.

    Only `scratch` is writable, bound at /work, which is how the work's
    out/art.npz survives to be read back here.
    """
    bwrap = shutil.which("bwrap")
    if not bwrap:
        # Unsandboxed fallback: correctness is unchanged, containment is not.
        return [sys.executable, script]

    # Not sys.executable: inside a venv that is a symlink which can hop through
    # a version-alias directory that would itself have to be bound. The real
    # interpreter plus the venv's site-packages on PYTHONPATH is the same
    # environment with no symlink chain to reproduce.
    interpreter = str(Path(sys.executable).resolve())
    packages = sysconfig.get_paths()["purelib"]

    binds: list[str] = []
    for host in ("/usr", "/bin", "/lib", "/lib64", sys.base_prefix, packages):
        if Path(host).exists():
            binds += ["--ro-bind", host, host]
    return [
        bwrap, *binds,
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--bind", str(scratch), "/work",
        "--chdir", "/work",
        "--setenv", "PYTHONPATH", packages,
        "--unshare-all",
        "--die-with-parent",
        interpreter, script,
    ]


def run_work(text: str, scratch: Path, timeout: int) -> str | None:
    """Execute the work in `scratch`. Returns a reason on failure, else None."""
    script = "work.py"
    (scratch / script).write_text(text)
    try:
        result = subprocess.run(
            sandbox_cmd(scratch, script),
            capture_output=True, text=True, cwd=scratch, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"the script did not finish within {timeout}s"
    except OSError as exc:
        return f"the script could not be run: {exc}"
    if result.returncode != 0:
        why = result.stderr.strip().splitlines()
        tail = why[-1] if why else f"exit {result.returncode}"
        return f"the script failed: {tail}"
    return None


def load_array(scratch: Path) -> tuple[np.ndarray | None, str | None]:
    art = scratch / ART_PATH
    if not art.is_file():
        return None, f"the script wrote no {ART_PATH.as_posix()}"
    try:
        # allow_pickle stays off: an npz is being read as data, not as code.
        with np.load(art, allow_pickle=False) as data:
            names = list(data.files)
            if len(names) != 1:
                return None, (
                    f"{ART_PATH.as_posix()} holds {len(names)} arrays "
                    f"({', '.join(names) or 'none'}); it must hold exactly one"
                )
            return data[names[0]], None
    except Exception as exc:  # np.load raises a wide variety on a bad file
        return None, f"{ART_PATH.as_posix()} could not be read as an npz: {exc}"


def check_array(arr: np.ndarray) -> str | None:
    if arr.shape != (SIZE, SIZE):
        return f"the array is {arr.shape}, not ({SIZE}, {SIZE})"
    if not np.issubdtype(arr.dtype, np.floating):
        return f"the array is {arr.dtype}, not a float dtype"
    if not np.isfinite(arr).all():
        return "the array contains NaN or infinity"
    return None


def render(arr: np.ndarray, dest: Path) -> None:
    """Greyscale PNG, min-max scaled so any range of floats is visible.

    A constant array has no range to scale and is drawn flat black rather than
    dividing by zero.
    """
    low, high = float(arr.min()), float(arr.max())
    span = high - low
    scaled = np.zeros_like(arr) if span == 0 else (arr - low) / span
    Image.fromarray((scaled * 255).round().astype(np.uint8), mode="L").save(dest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="the committed work to judge")
    parser.add_argument("--max-lines", type=int, default=100)
    parser.add_argument("--timeout", type=int, default=10,
                        help="seconds the script gets to finish")
    parser.add_argument("--render", action="store_true",
                        help="also write the image beside the work as a PNG")
    args = parser.parse_args(argv)

    try:
        text = args.work.read_text()
    except OSError as exc:
        print(f"cannot read {args.work}: {exc}", file=sys.stderr)
        return 2

    lines = len(text.splitlines())
    if lines > args.max_lines:
        print(f"{lines} lines, over the {args.max_lines}-line cap", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        reason = run_work(text, scratch, args.timeout)
        if reason is None:
            arr, reason = load_array(scratch)
        if reason is None:
            assert arr is not None
            reason = check_array(arr)
        if reason is not None:
            print(reason, file=sys.stderr)
            return 1
        if args.render:
            assert arr is not None
            render(arr, args.work.with_suffix(".png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
