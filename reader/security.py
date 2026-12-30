"""Browser request guards for a no-login private-network service."""
import ipaddress
import json
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

MAX_JSON_BYTES = 8192
_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "::1/128", "fc00::/7", "fe80::/10",
))
_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


def authority(value: str, scheme: str) -> tuple[str, int] | None:
    if (scheme not in {"http", "https"} or not value or len(value) > 256
            or any(ord(char) < 33 or ord(char) > 126 for char in value)
            or any(char in value for char in "/\\@?#%")):
        return None
    try:
        parts = urlsplit(f"{scheme}://{value}")
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host or port == 0:
        return None
    # Reject ambiguous bracketed or colon-containing hosts.
    if value.startswith("["):
        if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", value):
            return None
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
    elif not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", value):
        return None
    return host.lower(), port if port is not None else (443 if scheme == "https" else 80)


def allowed_host(host: str, explicit_hosts: frozenset[str]) -> bool:
    if host == "localhost" or host in explicit_hosts:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address.version == network.version and address in network for network in _PRIVATE_NETWORKS)


def configured_hosts(value: str) -> frozenset[str]:
    hosts = frozenset(host.strip().lower() for host in value.split(",") if host.strip())
    if any(not _HOSTNAME.fullmatch(host) or ".." in host for host in hosts):
        raise ValueError("WMR_ALLOWED_HOSTS must contain comma-separated exact DNS hostnames")
    return hosts


def check_request(request: Request, explicit_hosts: frozenset[str]) -> None:
    scheme = request.scope["scheme"]
    hosts = request.headers.getlist("host")
    host = authority(hosts[0], scheme) if len(hosts) == 1 else None
    if host is None or not allowed_host(host[0], explicit_hosts):
        raise HTTPException(400, "Untrusted Host")
    if request.method not in {"POST", "PATCH", "PUT", "DELETE"}:
        return

    origins = request.headers.getlist("origin")
    if origins:
        if len(origins) != 1 or not origins[0].startswith(f"{scheme}://"):
            raise HTTPException(403, "Cross-origin mutation refused")
        if authority(origins[0][len(scheme)+3:], scheme) != host:
            raise HTTPException(403, "Cross-origin mutation refused")
    if "cross-site" in request.headers.getlist("sec-fetch-site"):
        raise HTTPException(403, "Cross-origin mutation refused")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Invalid JSON constant")


async def read_bounded_body(request: Request, maximum_bytes: int, *, on_size=None) -> bytes:
    lengths = request.headers.getlist("content-length")
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0]):
            raise HTTPException(400, "Invalid Content-Length")
        if int(lengths[0]) > maximum_bytes:
            raise HTTPException(413, "Request body too large")
        if on_size is not None:
            await on_size(int(lengths[0]))
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > maximum_bytes:
            raise HTTPException(413, "Request body too large")
        if on_size is not None:
            await on_size(len(body) + len(chunk))
        body.extend(chunk)
    return bytes(body)


async def json_body(request: Request, maximum_bytes: int = MAX_JSON_BYTES, *, on_size=None) -> object:
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Content-Type must be application/json")
    body = await read_bounded_body(request, maximum_bytes, on_size=on_size)
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Invalid or ambiguous JSON body") from exc
