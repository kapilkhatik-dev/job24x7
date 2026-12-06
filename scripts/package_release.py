"""Build a source distribution that excludes local profiles and runtime state."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent.parent
CORE = (
    ".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json",
    ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".dockerignore", ".gitignore",
    ".mcp.json", "mcp.json", "mcp.codex.json", "plugin.json", "pyproject.toml", "README.md", "LICENSE", "Dockerfile",
    "job24x7/profile.example.json", "job24x7/sources.json", "job24x7/employer_boards.json",
    "scripts/package_release.py", "scripts/launch_mcp.py",
    "CHANGELOG.md", "CONTRIBUTING.md", "demo/shortlist.md", "demo/Applications.xlsx",
    "demo/job24x7-demo.gif",
    "docs/setup.md", "docs/sources.md", "docs/safety.md", "docs/architecture.md", "docs/roadmap.md",
    ".github/workflows/ci.yml", ".github/ISSUE_TEMPLATE/bug_report.yml", ".github/ISSUE_TEMPLATE/source_request.yml",
)


def sources():
    yield from (ROOT / name for name in CORE)
    yield from sorted((ROOT / "job24x7").glob("*.py"))
    yield from sorted((ROOT / "tests").glob("test_*.py"))
    skill = ROOT / "skills" / "job24x7"
    yield skill / "SKILL.md"
    yield skill / "agents" / "openai.yaml"
    yield from sorted((skill / "references").glob("*.md"))


def main():
    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    target = ROOT / "dist" / f'{manifest["name"]}-{manifest["version"]}.zip'
    target.parent.mkdir(exist_ok=True)
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for file in sources():
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT):
                raise ValueError(f"Source entry escapes the project: {file.name}")
            archive.write(file, file.relative_to(ROOT).as_posix())
    print(target)


if __name__ == "__main__":
    main()
