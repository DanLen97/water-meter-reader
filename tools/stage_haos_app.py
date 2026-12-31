"""Stage a local Supervisor app from the exact public Docker context allowlist.

Usage: python tools/stage_haos_app.py <new-directory>/water_meter_reader
The destination must not exist. No model, database, photo or credentials copied.
"""
from pathlib import Path, PurePosixPath
import argparse
import shutil

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/"water_meter_reader"


def stage(destination):
    rules=[line.strip() for line in (ROOT/".dockerignore").read_text().splitlines()
           if line.strip() and not line.startswith("#")]
    if not rules or rules[0]!="**":raise ValueError("Build context must default-deny")
    paths=[]
    for rule in rules[1:]:
        relative=PurePosixPath(rule[1:])
        if (not rule.startswith("!") or relative.is_absolute() or ".." in relative.parts
                or any(c in str(relative) for c in "*?[]\\")):
            raise ValueError("Only exact allowlisted names can be staged")
        source=ROOT/relative
        if source.resolve()!=source or not source.is_file():
            raise ValueError("Missing or symlinked public build file")
        paths.append(relative)
    config=(APP/"config.yaml").read_text()
    image_lines=[line for line in config.splitlines() if line.startswith("image:")]
    if len(image_lines)!=1:raise ValueError("Expected one release image name")
    local_config="\n".join(line for line in config.splitlines() if not line.startswith("image:"))+"\n"
    destination=Path(destination).absolute()
    if destination.exists() or destination.is_symlink():raise ValueError("Destination must not exist")
    destination.mkdir(parents=True,exist_ok=False)
    for relative in paths:
        target=destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/relative,target)
    shutil.copyfile(ROOT/".dockerignore",destination/".dockerignore")
    # The canonical Dockerfile's final stage is standalone. Supervisor builds
    # the last stage locally; append a single alias, never fork the runtime.
    with (destination/"Dockerfile").open("a",encoding="utf-8") as out:
        out.write("\nFROM haos AS local-app\n")
    (destination/"config.yaml").write_text(local_config,encoding="utf-8")
    for name in ("README.md","DOCS.md","CHANGELOG.md","icon.png","logo.png"):
        source=APP/name
        if source.is_file() and source.resolve()==source:shutil.copyfile(source,destination/name)
    return destination


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    print(stage(args.destination))
