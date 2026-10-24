"""Build-independent fresh wheel installation, without importing the checkout."""

# ruff: noqa: S603 -- fixed commands run only the newly created venv interpreter, never a shell.

import os
import subprocess
import tempfile
import venv
from pathlib import Path

root = Path(__file__).resolve().parents[1]
wheels = list((root / "dist").glob("*.whl"))
if len(wheels) != 1:
    raise SystemExit("Expected exactly one built wheel")
with tempfile.TemporaryDirectory(prefix="burn-replay-smoke-") as scratch:
    base = Path(scratch)
    venv.create(base / "venv", with_pip=True)
    scripts = base / "venv" / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    subprocess.run(
        [str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheels[0])],
        check=True,
        cwd=base,
        env=environment,
    )  # noqa: S603
    subprocess.run(
        [str(python), "-I", "-m", "burn_replay", "--version"], check=True, cwd=base, env=environment
    )  # noqa: S603
    subprocess.run(
        [str(python), "-I", "-m", "unittest", "discover", "-s", str(root / "tests"), "-v"],
        check=True,
        cwd=base,
        env=environment,
    )  # noqa: S603
