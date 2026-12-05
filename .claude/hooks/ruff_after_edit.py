"""PostToolUse hook: format and lint a Python file right after Claude edits it.

Reads the hook payload from stdin. Applies safe `ruff check --fix` fixes, formats with
`ruff format`, and if lint errors remain, exits 2 so Claude sees them and fixes them in the same turn.
Never blocks on its own failure (missing ruff, odd payload): it exits 0.
"""

import json
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path or not file_path.endswith(".py"):
        return 0
    path = Path(file_path).resolve()
    if PROJECT not in path.parents or ".venv" in path.parts or not path.exists():
        return 0

    def ruff(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["uv", "run", "--quiet", "ruff", *args, str(path)],
            cwd=PROJECT,
            capture_output=True,
            text=True,
        )

    try:
        result = ruff("check", "--fix", "--quiet", "--output-format", "concise")
        ruff("format", "--quiet")  # after the fixes, so removed imports leave no blank lines
    except OSError:
        return 0
    if result.returncode != 0 and result.stdout.strip():
        print(f"ruff found problems it could not fix in {path.name}:\n{result.stdout}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
