"""Private-network camera source policy and single-still acquisition."""
from dataclasses import dataclass
import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

from .security import authority

_PRIVATE_CAMERA_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))
_LOCAL_TEST_NETWORKS = tuple(ipaddress.ip_network(network) for network in ("127.0.0.0/8", "::1/128"))


@dataclass
class CameraError(Exception):
    code: str
    detail: str
    status: int


def invalid_source(detail: str) -> CameraError:
    return CameraError("invalid_source", detail, 422)


@dataclass(frozen=True)
class CameraPolicy:
    # Not configurable by any HTTP or environment input.
    allow_loopback_for_tests: bool = False

    def normalize_url(self, url: object) -> str:
        if (not isinstance(url, str) or not 1 <= len(url) <= 1024
                or any(not 33 <= ord(char) <= 126 for char in url)
                or any(char in url for char in "\\?#")):
            raise invalid_source("Use a local HTTP(S) camera URL without a query or fragment")
        try:
            parts = urlsplit(url)
        except ValueError:
            raise invalid_source("Invalid camera URL") from None
        parsed = authority(parts.netloc, parts.scheme)
        if parsed is None:
            raise invalid_source("Use HTTP(S) and a literal private IP address without URL credentials")
        host, port = parsed
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise invalid_source("Use a literal private IP address; camera hostnames are not supported") from None
        networks = _PRIVATE_CAMERA_NETWORKS + (_LOCAL_TEST_NETWORKS if self.allow_loopback_for_tests else ())
        if not any(address.version == network.version and address in network for network in networks):
            raise invalid_source("Camera IP must be a private LAN address")
        # Only standard URL path characters and valid percent-encoded octets.
        path = parts.path or "/"
        if not re.fullmatch(r"/(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*", path):
            raise invalid_source("Camera URL has an invalid path")
        if any(int(octet, 16) < 32 or int(octet, 16) in {127, 35, 63, 92}
               for octet in re.findall(r"%([0-9A-Fa-f]{2})", path)):
            raise invalid_source("Camera URL has an invalid encoded path")
        host = f"[{address}]" if address.version == 6 else str(address)
        default_port = 443 if parts.scheme == "https" else 80
        suffix = "" if port == default_port else f":{port}"
        return f"{parts.scheme}://{host}{suffix}{path}"


def source_origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def credentials_from(data: dict) -> dict:
    present = {"username", "password"} & data.keys()
    if not present:
        return {}
    if present != {"username", "password"}:
        raise invalid_source("Supply both camera credential fields, or clear both")
    username, password = data["username"], data["password"]
    if username is None and password is None:
        return {"username": None, "password": None}
    if (not isinstance(username, str) or not isinstance(password, str)
            or not 1 <= len(username) <= 128 or not 1 <= len(password) <= 256
            or ":" in username
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in username + password)):
        raise invalid_source("Enter valid camera Basic authentication credentials or clear both")
    return {"username": username, "password": password}


# HTTPX keeps its per-request I/O timeouts; the outer deadline additionally
# bounds slow streams that continually send small chunks.
async def fetch_jpeg(source: dict, policy: CameraPolicy, *, timeout_seconds: float = 8):
    import asyncio
    import httpx
    from starlette.concurrency import run_in_threadpool
    from .images import ImageError, MAX_IMAGE_BYTES, verify_jpeg

    # Revalidate immediately before any connection, even persisted URLs.
    url = policy.normalize_url(source["url"])
    auth = None if source["username"] is None else httpx.BasicAuth(source["username"], source["password"])
    headers = {"Accept":"image/jpeg", "Accept-Encoding":"identity", "Cache-Control":"no-cache, no-store",
               "Pragma":"no-cache"}
    try:
        async with asyncio.timeout(timeout_seconds):
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                         timeout=httpx.Timeout(timeout_seconds)) as client:
                async with client.stream("GET", url, headers=headers, auth=auth) as response:
                    if 300 <= response.status_code < 400:
                        raise CameraError("camera_redirect", "Camera redirects are not followed", 502)
                    if response.status_code in {401, 403}:
                        raise CameraError("camera_auth", "Camera authentication failed", 502)
                    if response.status_code != 200:
                        raise CameraError("camera_http", "Camera returned an unsuccessful HTTP response", 502)
                    types = response.headers.get_list("content-type")
                    encodings = response.headers.get_list("content-encoding")
                    if (len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "image/jpeg"
                            or (encodings and [v.strip().lower() for v in encodings] != ["identity"])):
                        raise CameraError("image_type", "Camera must return an uncompressed image/jpeg response", 502)
                    lengths = response.headers.get_list("content-length")
                    if lengths and (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0])):
                        raise CameraError("image_invalid", "Camera returned an invalid response length", 502)
                    if lengths and int(lengths[0]) > MAX_IMAGE_BYTES:
                        raise CameraError("image_size", "JPEG exceeds the 5 MiB limit", 502)
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > MAX_IMAGE_BYTES:
                            raise CameraError("image_size", "JPEG exceeds the 5 MiB limit", 502)
                        body.extend(chunk)
    except (httpx.TimeoutException, TimeoutError):
        raise CameraError("camera_timeout", "Camera capture timed out", 504) from None
    except httpx.HTTPError:
        raise CameraError("camera_connection", "Could not connect to the camera or read its response", 502) from None
    try:
        return await run_in_threadpool(verify_jpeg, bytes(body))
    except ImageError as exc:
        raise CameraError(exc.code, exc.detail, 502) from None
