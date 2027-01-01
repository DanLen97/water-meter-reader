"""Maintain the shared Water Meter Reader release version (no Git writes)."""
from pathlib import Path
import argparse
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SEMV = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
FIELDS = {
    "web/app.js": r"^const APP_VERSION = '([^']+)';$",
    "water_meter_reader/config.yaml": r'^version: "([^\"]+)"$',
    "Dockerfile": r"^ARG BUILD_VERSION=([^\s]+)$",
}
CHANGELOG = "water_meter_reader/CHANGELOG.md"
CHANGELOG_LINE = r"^## ([^ ]+) \(experimental\)$"


def parse(value):
    match = re.fullmatch(SEMV, value)
    if match is None:
        raise ValueError("Expected MAJOR.MINOR.PATCH with no leading zeroes")
    return tuple(map(int, match.groups()))


def increment(value, kind):
    a, b, c = parse(value)
    if kind == "patch":
        return f"{a}.{b}.{c+1}"
    if kind == "minor":
        return f"{a}.{b+1}.0"
    if kind == "major":
        return f"{a+1}.0.0"
    raise ValueError("Unknown bump")


def field(text, pattern):
    matches = re.findall(pattern, text, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError("Missing or duplicate version field")
    parse(matches[0])
    return matches[0]


def current_version(root=ROOT):
    found = {name: field((root/name).read_text(encoding="utf-8"), pattern)
             for name, pattern in FIELDS.items()}
    version = found["web/app.js"]
    headings = re.findall(CHANGELOG_LINE, (root/CHANGELOG).read_text(encoding="utf-8"), re.MULTILINE)
    if len(set(found.values())) != 1 or not headings or headings[0] != version:
        raise ValueError(f"Version mismatch: {found}; top changelog entry {headings[:1]}")
    return version


def runtime_changed(paths):
    return any(path.startswith(("reader/", "web/", "demo_camera/")) or path in
               {"Dockerfile", ".dockerignore", "requirements.txt", "repository.yaml",
                "water_meter_reader/config.yaml", "water_meter_reader/start.py"} or
               (path.startswith("compose.") and path.endswith(".yaml")) for path in paths)


def verify_bump(previous, current, paths):
    parse(previous); parse(current)
    if current == previous:
        if runtime_changed(paths):
            raise ValueError("Runtime changes require a SemVer bump (tools/version.py bump patch|minor|major)")
    elif current not in {increment(previous, k) for k in ("patch", "minor", "major")}:
        raise ValueError("Version must advance by exactly one valid patch, minor, or major step")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, timeout=30).stdout


def check_base(base, current, root=ROOT):
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("Expected full base commit SHA")
    old = git(root, "show", f"{base}:water_meter_reader/config.yaml").decode("utf-8")
    previous = field(old, FIELDS["water_meter_reader/config.yaml"])
    paths = git(root, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--").decode("utf-8").split("\0")
    verify_bump(previous, current, paths)


def bump(kind, note, root=ROOT):
    if not note.strip() or any(c in note for c in "\r\n"):
        raise ValueError("A single nonempty changelog note is required")
    old = current_version(root)
    new = increment(old, kind)
    updates = {}
    for name, pattern in FIELDS.items():
        path = root/name
        text = path.read_text(encoding="utf-8")
        updates[path] = re.sub(pattern, lambda m: m.group(0).replace(old, new), text, flags=re.MULTILINE)
    path = root/CHANGELOG
    text = path.read_text(encoding="utf-8")
    first = re.search(CHANGELOG_LINE, text, re.MULTILINE)
    updates[path] = text[:first.start()] + f"## {new} (experimental)\n\n- {note.strip()}\n\n" + text[first.start():]
    for path, text in updates.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    return current_version(root)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--base", help="Exact PR base commit SHA")
    inc = commands.add_parser("bump")
    inc.add_argument("kind", choices=("patch", "minor", "major"))
    inc.add_argument("--note", required=True, help="One-line changelog entry")
    args = cli.parse_args()
    try:
        if args.command == "bump":
            version = bump(args.kind, args.note)
        else:
            version = current_version()
            if args.base:
                check_base(args.base, version)
        print(version)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        cli.exit(1, f"Version check failed: {error}\n")


if __name__ == "__main__":
    main()
