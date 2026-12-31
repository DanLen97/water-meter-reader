"""Download only explicitly licensed, pinned data; fail closed on hash mismatch."""
import argparse
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parent
MANIFEST = json.loads((ROOT / "inputs.json").read_text(encoding="utf-8"))
PINNED_URLS = frozenset(entry["url"] for entry in MANIFEST["datasets"])
# Exact observed delivery host. Do not follow redirects to arbitrary hosts.
CDN_HOST = "us.aws.cdn.hf.co"
READ_TIMEOUT = 15
FILE_TIMEOUT = 180
TOTAL_TIMEOUT = 300
MAX_REDIRECTS = 5
CHUNK_BYTES = 64 * 1024


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path, expected, size_bytes=None):
    if not path.is_file():
        raise FileNotFoundError(f"Missing verified input: {path}")
    if size_bytes is not None and path.stat().st_size != size_bytes:
        raise ValueError(f"Size mismatch: {path}")
    if sha256(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def verify_inputs(root=ROOT, manifest=MANIFEST):
    for entry in manifest["fonts"]:
        verify_file(root / entry["path"], entry["sha256"])
    for entry in manifest["datasets"]:
        verify_file(root / entry["path"], entry["sha256"], entry["size_bytes"])


def _validated_url(url, original):
    """Only the exact pinned source and the observed, exact HF CDN host."""
    if (original not in PINNED_URLS or not isinstance(url, str)
            or len(url) > 16384 or any(c.isspace() or ord(c) < 32 for c in url)
            or "\\" in url):
        raise ValueError("Invalid training-data URL")
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https"
                 and parts.username is None and parts.password is None
                 and parts.port in (None, 443) and not parts.fragment
                 and parts.hostname in ("huggingface.co", CDN_HOST)
                 and parts.netloc.lower() in (parts.hostname, parts.hostname + ":443"))
    except ValueError:
        valid = False
    if not valid or (parts.hostname == "huggingface.co" and url != original):
        raise ValueError("Training-data redirect is outside the pinned HTTPS endpoints")
    return parts


def _fetch(original, stream, entry):
    """Network worker: manually follow only verified HTTPS redirects."""
    expected = entry["size_bytes"]
    url = original
    for redirect_number in range(MAX_REDIRECTS + 1):
        parts = _validated_url(url, original)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        connection = http.client.HTTPSConnection(parts.hostname, port=443, timeout=READ_TIMEOUT)
        try:
            connection.request("GET", target, headers={"Accept-Encoding": "identity"})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    locations = response.headers.get_all("Location", [])
                    if redirect_number == MAX_REDIRECTS or len(locations) != 1:
                        raise ValueError("Training-data redirect limit or malformed redirect")
                    location = locations[0]
                    if any(c.isspace() or ord(c) < 32 for c in location) or "\\" in location:
                        raise ValueError("Malformed training-data redirect")
                    url = urljoin(url, location)
                    _validated_url(url, original)
                    continue
                if response.status != 200:
                    raise ValueError(f"Unexpected training-data HTTP status: {response.status}")
                lengths = response.headers.get_all("Content-Length", [])
                if lengths and (len(lengths) != 1 or lengths[0] != str(expected)):
                    raise ValueError("Training-data Content-Length differs from pinned size")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Unexpected training-data Content-Encoding")
                total = 0
                digest = hashlib.sha256()
                while True:
                    # Read at most one byte past the cap; do not write it.
                    chunk = response.read1(min(CHUNK_BYTES, expected - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected:
                        raise ValueError("Training-data response exceeds pinned size")
                    stream.write(chunk)
                    digest.update(chunk)
                if total != expected:
                    raise ValueError("Training-data response is shorter than pinned size")
                if digest.hexdigest() != entry["sha256"]:
                    raise ValueError("Training-data SHA-256 mismatch")
                return
        finally:
            connection.close()
    raise ValueError("Training-data redirect limit exceeded")


def _run_fetch(entry, pending, timeout):
    # A separate, killable process enforces a wall-clock deadline, including
    # DNS, TLS/headers, redirects or a peer deliberately trickling body bytes.
    try:
        with pending.open("wb") as stream:
            subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "_fetch", entry["url"]],
                stdout=stream, timeout=timeout, check=True,
            )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Training-data download deadline exceeded") from exc
    except subprocess.CalledProcessError:
        raise ValueError("Training-data download failed") from None


def download(root=ROOT, manifest=MANIFEST):
    deadline = time.monotonic() + TOTAL_TIMEOUT
    for entry in manifest["fonts"]:
        verify_file(root / entry["path"], entry["sha256"])
    for entry in manifest["datasets"]:
        _validated_url(entry["url"], entry["url"])
        target = root / entry["path"]
        if target.exists():
            verify_file(target, entry["sha256"], entry["size_bytes"])
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        remaining = min(FILE_TIMEOUT, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("Training-data download deadline exceeded")
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            _run_fetch(entry, pending, remaining)
            if time.monotonic() > deadline:
                raise TimeoutError("Training-data download deadline exceeded")
            verify_file(pending, entry["sha256"], entry["size_bytes"])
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
    # Private worker invocation; only the four committed manifest URLs can
    # select an entry. The parent owns the temporary file and atomic install.
    if len(sys.argv) == 3 and sys.argv[1] == "_fetch":
        original = sys.argv[2]
        entry = next((e for e in MANIFEST["datasets"] if e["url"] == original), None)
        if entry is None:
            raise ValueError("Unpinned training-data URL")
        try:
            _fetch(original, sys.stdout.buffer, entry)
        except (ValueError, OSError, http.client.HTTPException):
            # Avoid disclosing signed CDN query strings from transport errors.
            print("Training-data transfer failed; no data installed.", file=sys.stderr)
            return 1
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["download", "verify"])
    args = parser.parse_args()
    (download if args.command == "download" else verify_inputs)()
    print("All pinned inputs verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
