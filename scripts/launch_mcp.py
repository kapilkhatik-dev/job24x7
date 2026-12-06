"""Start the separately installed runtime from a cached agent plugin."""

import os
from pathlib import Path
import subprocess
import sys


def main():
    default = Path.home() / ".job24x7" / "runtime"
    runtime = Path(os.environ.get("JOB24X7_RUNTIME", default)).expanduser().resolve()
    interpreter = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not interpreter.is_file():
        print(f"Job24x7 runtime missing at {interpreter}. Install it using the GitHub README.", file=sys.stderr)
        return 1
    return subprocess.call([str(interpreter), "-m", "job24x7.mcp_server"])


if __name__ == "__main__":
    raise SystemExit(main())
