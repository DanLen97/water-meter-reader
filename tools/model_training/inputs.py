"""Download only explicitly licensed, pinned data; fail closed on hash mismatch."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
MANIFEST = json.loads((ROOT / "inputs.json").read_text(encoding="utf-8"))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path, expected):
    if not path.is_file():
        raise FileNotFoundError(f"Missing verified input: {path}")
    if sha256(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def verify_inputs(root=ROOT, manifest=MANIFEST):
    for entry in manifest["fonts"] + manifest["datasets"]:
        verify_file(root / entry["path"], entry["sha256"])


def download(root=ROOT, manifest=MANIFEST):
    for entry in manifest["fonts"]:
        verify_file(root / entry["path"], entry["sha256"])
    for entry in manifest["datasets"]:
        target = root / entry["path"]
        if target.exists():
            verify_file(target, entry["sha256"])
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            pending = Path(tmp.name)
            try:
                with urlopen(entry["url"], timeout=120) as response:
                    for chunk in iter(lambda: response.read(1024 * 1024), b""):
                        tmp.write(chunk)
            except Exception:
                tmp.close()
                pending.unlink(missing_ok=True)
                raise
        try:
            verify_file(pending, entry["sha256"])
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
    verify_inputs(root, manifest)


def verify_v1(directory):
    receipt = json.loads((directory / "v1-provenance.json").read_text(encoding="utf-8"))
    if receipt["recipe"] != "original-strip-v1":
        raise ValueError("V2 requires the locally trained V1 recipe")
    verify_file(directory / "strip-original.pth", receipt["checkpoint_sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["download", "verify"])
    args = parser.parse_args()
    (download if args.command == "download" else verify_inputs)()
    print("All pinned inputs verified.")


if __name__ == "__main__":
    main()
