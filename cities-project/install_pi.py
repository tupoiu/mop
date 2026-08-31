#!/usr/bin/env python3
"""Install the `pi` agent harness so it runs under Bun.

Why this script exists: pi requires Node >= 22.19 (it imports `globSync` from
`node:fs`), but this container ships Node 20. Bun implements a newer Node API
surface, so pi runs fine under Bun -- we just have to stop the launcher from
handing the script to `node`.

Run it with:  python3 install_pi.py
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
BUN_BIN = HOME / ".bun" / "bin"
PI_PACKAGE = "@earendil-works/pi-coding-agent"
PI_CLI = HOME / ".bun/install/global/node_modules" / PI_PACKAGE / "dist/bundle/cli.js"
PI_LAUNCHER = BUN_BIN / "pi"

# Every subprocess gets ~/.bun/bin on PATH, so this works even in a shell that
# hasn't picked it up yet.
ENV = {**os.environ, "PATH": f"{BUN_BIN}{os.pathsep}{os.environ['PATH']}"}


def run(command, **kwargs):
    """Run a command, streaming its output. Raises if it fails."""
    print(f"  $ {' '.join(command)}")
    return subprocess.run(command, check=True, env=ENV, **kwargs)


def have(program):
    return shutil.which(program, path=ENV["PATH"]) is not None


def install_bun():
    if have("bun"):
        version = subprocess.run(
            ["bun", "--version"], capture_output=True, text=True, env=ENV
        ).stdout.strip()
        print(f"Bun {version} already installed.")
        return

    print("Installing Bun...")
    if not have("curl"):
        sys.exit("error: curl is required to install Bun. Install curl and retry.")
    # bun.sh/install is a bash script; `sh` is not enough.
    run(["bash", "-c", "curl -fsSL https://bun.sh/install | bash"])


def install_pi():
    print(f"Installing {PI_PACKAGE}...")
    run(["bun", "install", "-g", PI_PACKAGE])
    if not PI_CLI.exists():
        sys.exit(f"error: expected pi entrypoint at {PI_CLI}, but it is missing.")


def write_launcher():
    """Replace Bun's launcher with one that runs pi under Bun instead of Node.

    `bun install -g` links bin entries as symlinks to the package's script. That
    script begins with `#!/usr/bin/env node`, so the kernel launches Node -- which
    is too old here. A real wrapper script puts Bun back in the runtime slot.
    """
    print(f"Writing Bun launcher to {PI_LAUNCHER}...")
    script = (
        "#!/bin/sh\n"
        "# Run pi under Bun: this image has Node 20, but pi needs Node >= 22.19.\n"
        f'exec bun "{PI_CLI}" "$@"\n'
    )
    PI_LAUNCHER.unlink(missing_ok=True)  # it is a symlink; unlink, do not write through
    PI_LAUNCHER.write_text(script)
    PI_LAUNCHER.chmod(0o755)


def add_to_path():
    """Ensure ~/.bun/bin is on PATH by updating the user's shell profiles.

    We append an idempotent export line to each existing profile (and to
    ~/.profile as a fallback) so new shells find `pi` without any manual step.
    """
    export_line = f'export PATH="{BUN_BIN}:$PATH"'
    marker = "# Added by install_pi.py: put Bun global bins (pi) on PATH"
    block = f"\n{marker}\n{export_line}\n"

    candidates = [
        HOME / ".bashrc",
        HOME / ".zshrc",
        HOME / ".profile",
    ]
    targets = [p for p in candidates if p.exists()]
    if not targets:
        targets = [HOME / ".profile"]  # create a sensible default

    for profile in targets:
        existing = profile.read_text() if profile.exists() else ""
        if marker in existing or export_line in existing:
            print(f"PATH already configured in {profile}.")
            continue
        print(f"Adding {BUN_BIN} to PATH in {profile}...")
        with profile.open("a") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write(block)


def verify():
    print("Verifying...")
    result = subprocess.run(
        ["pi", "--version"], capture_output=True, text=True, env=ENV
    )
    if result.returncode != 0:
        print(result.stdout[-2000:] or result.stderr[-2000:], file=sys.stderr)
        sys.exit("error: `pi --version` failed.")
    print(f"  pi {result.stdout.strip()}")


def main():
    install_bun()
    install_pi()
    write_launcher()
    add_to_path()
    verify()

    print("\nDone. Next steps:")
    if BUN_BIN.as_posix() not in os.environ.get("PATH", "").split(os.pathsep):
        # A child process can't edit this shell's PATH, so hand the user a
        # one-liner they can run (or eval) to update the current terminal now.
        print("  # add pi to PATH in THIS terminal right now:")
        print(f'  export PATH="{BUN_BIN}:$PATH"')
        print("  # (already added to your shell profile for future terminals)")
    print("  export ANTHROPIC_API_KEY=sk-ant-...  # or run `pi` and use /login")
    print("  pi                                   # interactive")
    print("\nNote: re-running `bun install -g` or `pi update --self` restores the")
    print("Node launcher. Re-run this script to fix it.")


if __name__ == "__main__":
    main()
