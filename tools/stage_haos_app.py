"""Stage a local Supervisor app from one committed, public Docker context.

Usage: python tools/stage_haos_app.py <new-directory>/water_meter_reader [--revision HEAD]
Only exact tracked regular blobs in that commit are read; never worktree bytes,
symlinks, untracked assets, private datasets or model packages.
"""
from pathlib import Path, PurePosixPath
import argparse
import os
import re
import subprocess

ROOT=Path(__file__).resolve().parents[1]
APP="water_meter_reader"
REQUIRED_DOCS=("README.md","DOCS.md","CHANGELOG.md")
OPTIONAL_ASSETS=("icon.png","logo.png")
MAX_PATHS=128
MAX_FILE_BYTES=2*1024*1024
MAX_TOTAL_BYTES=8*1024*1024
_BLOB_MODE={b"100644",b"100755"}
_OID=re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
# Accept only known runtime file classes. The exact set is taken from the
# same commit's default-deny .dockerignore, not from disk or a recursive glob.
_PUBLIC_PATH=re.compile(r"(?:Dockerfile|requirements\.txt|reader/[a-z_][a-z0-9_]*\.py|"
                        r"web/[a-z0-9][a-z0-9-]*\.(?:html|css|js|mjs)|water_meter_reader/start\.py)")


def _git(repository,*arguments):
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0",GIT_OPTIONAL_LOCKS="0",GIT_NO_LAZY_FETCH="1",
               GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    try:
        return subprocess.run(["git","--no-pager","--no-replace-objects","--literal-pathspecs",
                               "-C",str(repository),*arguments],env=env,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,check=True,timeout=20).stdout
    except (OSError,subprocess.SubprocessError):
        raise ValueError("Could not read the selected Git revision") from None


class _Snapshot:
    def __init__(self,repository,revision):
        if (not isinstance(revision,str) or not 1<=len(revision)<=256
                or any(not 33<=ord(c)<=126 for c in revision)):
            raise ValueError("Invalid Git revision")
        self.repository=repository
        oid=_git(repository,"rev-parse","--verify","--end-of-options",revision+"^{commit}").strip()
        if not _OID.fullmatch(oid):raise ValueError("Invalid Git commit identity")
        self.commit=oid.decode("ascii")
        self.total=0

    def read(self,name,*,optional=False):
        # `ls-tree` exact literal path validates mode/name before opening the
        # referenced blob. A missing optional icon is absent, never read from disk.
        listed=_git(self.repository,"ls-tree","-z",self.commit,"--",name)
        if not listed:
            if optional:return None
            raise ValueError("Required public file missing in selected revision")
        records=listed.split(b"\0")
        if len(records)!=2 or records[1]!=b"":raise ValueError("Unexpected Git tree record")
        try:
            metadata,path=records[0].split(b"\t",1)
            mode,kind,oid=metadata.split(b" ")
        except ValueError:
            raise ValueError("Unexpected Git tree record") from None
        if mode not in _BLOB_MODE or kind!=b"blob" or not _OID.fullmatch(oid) or path!=name.encode("ascii"):
            raise ValueError("Public staging requires a tracked regular file")
        blob=oid.decode("ascii")
        size_text=_git(self.repository,"cat-file","-s",blob).strip()
        if not re.fullmatch(rb"[0-9]{1,10}",size_text):raise ValueError("Invalid Git blob size")
        size=int(size_text)
        if size>MAX_FILE_BYTES or self.total+size>MAX_TOTAL_BYTES:
            raise ValueError("Selected public staging content exceeds byte limits")
        # Read the object itself, without checkout filters or any worktree path.
        content=_git(self.repository,"cat-file","blob",blob)
        if len(content)!=size:raise ValueError("Git blob size changed")
        self.total+=size
        return content


def stage(destination,revision="HEAD",*,repository=ROOT):
    snapshot=_Snapshot(repository,revision)
    ignore=snapshot.read(".dockerignore")
    rules=[line.strip() for line in ignore.decode("utf-8").splitlines()
           if line.strip() and not line.startswith("#")]
    if not rules or rules[0]!="**":raise ValueError("Build context must default-deny")
    if not 1<len(rules)<=MAX_PATHS+1:raise ValueError("Invalid public path count")
    paths=[]
    for rule in rules[1:]:
        name=rule[1:]
        if not rule.startswith("!") or not _PUBLIC_PATH.fullmatch(name) or name in paths:
            raise ValueError("Only exact allowlisted runtime names can be staged")
        paths.append(name)
    if not {"Dockerfile","requirements.txt","water_meter_reader/start.py"}.issubset(paths):
        raise ValueError("Expected shared HA runtime build files")
    # Verify/read every authorized blob before creating the destination. There
    # is no fallback to a dirty/untracked working tree file on any error.
    files={name:snapshot.read(name) for name in paths}
    files[".dockerignore"]=ignore
    config=snapshot.read(f"{APP}/config.yaml").decode("utf-8")
    image_lines=[line for line in config.splitlines() if line.startswith("image:")]
    if len(image_lines)!=1:raise ValueError("Expected one release image name")
    local_config="\n".join(line for line in config.splitlines() if not line.startswith("image:"))+"\n"
    files["config.yaml"]=local_config.encode("utf-8")
    for name in REQUIRED_DOCS:
        files[name]=snapshot.read(f"{APP}/{name}")
    for name in OPTIONAL_ASSETS:
        content=snapshot.read(f"{APP}/{name}",optional=True)
        if content is not None:files[name]=content
    # Supervisor builds the final stage locally; append a single alias to the
    # committed canonical Dockerfile, never fork the shared runtime.
    files["Dockerfile"]+=b"\nFROM haos AS local-app\n"
    destination=Path(destination).absolute()
    if destination.exists() or destination.is_symlink():raise ValueError("Destination must not exist")
    destination.mkdir(parents=True,exist_ok=False)
    for name,content in files.items():
        target=destination/PurePosixPath(name)
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(content)
    return destination


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination",type=Path)
    parser.add_argument("--revision",default="HEAD",help="Committed Git revision to stage (default: HEAD)")
    args=parser.parse_args()
    print(stage(args.destination,args.revision))
