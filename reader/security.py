"""Browser request guards for a no-login private-network service."""
import ipaddress
import json
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from .images import ImageError, MAX_BASE64_JPEG_CHARS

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


async def json_bytes(request: Request, maximum_bytes: int = MAX_JSON_BYTES, *, on_size=None) -> bytes:
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Content-Type must be application/json")
    return await read_bounded_body(request, maximum_bytes, on_size=on_size)


def parse_json_bytes(body: bytes) -> object:
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Invalid or ambiguous JSON body") from exc


async def json_body(request: Request, maximum_bytes: int = MAX_JSON_BYTES, *, on_size=None) -> object:
    return parse_json_bytes(await json_bytes(request, maximum_bytes, on_size=on_size))


MAX_CALIBRATION_METADATA_BYTES = 65536
MAX_CALIBRATION_JSON_DEPTH = 12
MAX_CALIBRATION_JSON_TOKENS = 4096
MAX_CALIBRATION_STRING_BYTES = 4096
MAX_CALIBRATION_PRIMITIVE_BYTES = 64
_JSON_SPACE = re.compile(rb"[ \t\r\n]*")
_JSON_PRIMITIVE = re.compile(rb'[^ \t\r\n\[\]{}:,"]+')
_BASE64_LITERAL = re.compile(rb"[A-Za-z0-9+/]*={0,2}")
_IMAGE_FIELD = b'"reference_jpeg_base64"'


def _configuration_limit(detail):
    raise HTTPException(413, f"Configuration JSON {detail}")


def _small_string_end(body, start):
    position = start + 1
    while position < len(body):
        if position - start - 1 > MAX_CALIBRATION_STRING_BYTES:
            _configuration_limit("string exceeds the metadata limit")
        byte = body[position]
        if byte == 34:  # quote
            return position
        if byte == 92:  # escape, skip the next byte; full JSON syntax checked later
            position += 1
        position += 1
    raise HTTPException(422, "Invalid or ambiguous JSON body")


def parse_calibration_json(body: bytes) -> object:
    """Preflight lexical structure before materializing any JSON objects.

    The only large token is the *one literal root-object JPEG field*;
    skip its ASCII content with bounded C-level operations. No recursive
    parser or unbounded token list is used here. The strict regular JSON
    parser subsequently checks grammar, UTF-8, and duplicate keys.
    """
    position = 0
    tokens = 0
    image_bytes = 0
    seen_image = False
    stack = []
    previous = None
    pending_image = None

    def check_metadata():
        if position - image_bytes > MAX_CALIBRATION_METADATA_BYTES:
            _configuration_limit("metadata exceeds 64 KiB")

    while position < len(body):
        position = _JSON_SPACE.match(body, position).end()
        check_metadata()
        if position == len(body):
            break
        tokens += 1
        if tokens > MAX_CALIBRATION_JSON_TOKENS:
            _configuration_limit("exceeds structural token limits")
        byte = body[position]
        if byte == 34:
            if pending_image == "value" and stack == [123] and previous == 58:
                if seen_image:
                    raise HTTPException(422, "Duplicate reference JPEG field")
                end = body.find(b'"', position+1)
                if end < 0:
                    raise HTTPException(422, "Invalid or ambiguous JSON body")
                length = end-position-1
                if length > MAX_BASE64_JPEG_CHARS:
                    raise ImageError("image_size", "JPEG exceeds the 5 MiB limit", 413)
                if not _BASE64_LITERAL.fullmatch(body, position+1, end):
                    raise ImageError("image_invalid", "Reference must be literal JPEG base64", 422)
                image_bytes = length
                seen_image = True
                pending_image = None
            else:
                end = _small_string_end(body, position)
                pending_image = ("colon" if stack == [123] and previous in (123, 44)
                                 and body[position:end+1] == _IMAGE_FIELD else None)
            position = end+1
            previous = "string"
        elif byte in (123, 91):  # object/array start
            stack.append(byte)
            if len(stack) > MAX_CALIBRATION_JSON_DEPTH:
                _configuration_limit("exceeds structural depth limits")
            pending_image = None
            previous = byte
            position += 1
        elif byte in (125, 93):  # matching end
            if not stack or stack.pop() != (123 if byte == 125 else 91):
                raise HTTPException(422, "Invalid or ambiguous JSON body")
            pending_image = None
            previous = byte
            position += 1
        elif byte in (44, 58):
            pending_image = "value" if byte == 58 and pending_image == "colon" else None
            previous = byte
            position += 1
        else:
            primitive = _JSON_PRIMITIVE.match(body, position)
            if primitive is None:
                raise HTTPException(422, "Invalid or ambiguous JSON body")
            if primitive.end() - position > MAX_CALIBRATION_PRIMITIVE_BYTES:
                _configuration_limit("primitive token exceeds the metadata limit")
            position = primitive.end()
            pending_image = None
            previous = "primitive"
        check_metadata()

    if stack:
        raise HTTPException(422, "Invalid or ambiguous JSON body")
    return parse_json_bytes(body)
