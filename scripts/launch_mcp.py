"""Launch the matching Job24x7 runtime for a GitHub-installed plugin."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    release = json.loads((Path(__file__).resolve().parent.parent / "plugin.json").read_text(encoding="utf-8"))["version"]
    default = Path.home() / ".job24x7" / "runtime"
    runtime = Path(os.environ.get("JOB24X7_RUNTIME", default)).expanduser().resolve()
    interpreter = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if interpreter.is_file():
        check = subprocess.run(
            [str(interpreter), "-I", "-c", "from importlib.metadata import version; print(version('job24x7'))"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
        )
        if check.returncode == 0 and check.stdout.strip() == release:
            return subprocess.call([str(interpreter), "-m", "job24x7.mcp_server"])
    uvx = shutil.which("uvx")
    if uvx:
        package = f"job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v{release}"
        return subprocess.call([uvx, "--from", package, "job24x7-mcp"])
    print(f"Job24x7 {release} needs uvx on PATH or the matching local runtime. See docs/setup.md.",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
