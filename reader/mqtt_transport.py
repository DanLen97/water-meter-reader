"""Private LAN MQTT settings and bounded one-generation Paho transport.

No connection at import/configuration time. Actual network is only driven by
the optional output worker with an explicitly authorized current snapshot.
No actual client or credential is shared with the HTTP/browser interface.
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from hashlib import sha256
import ipaddress
import re
import secrets
import socket
import ssl
import time
import unicodedata
from typing import Callable
from urllib.parse import urlsplit

from .mqtt_output import MqttReconciler, OutputSnapshot, ReconcileResult

_PRIVATE=tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","fc00::/7"))
_LOOPBACK=tuple(ipaddress.ip_network(v) for v in ("127.0.0.0/8","::1/128"))
_ID=re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
_KINDS="(?:water|quality|last_valid|status|errors)"

@dataclass(frozen=True)
class BrokerEndpoint:
    url: str
    host: str
    port: int
    tls: bool

    @property
    def key(self) -> str:
        # Fixed HA namespace is included. This is a local bookkeeping
        # identity, NOT cryptographic proof that a reused IP is the same broker.
        return sha256(("wmr-broker-v1:homeassistant:"+self.url).encode()).hexdigest()

@dataclass(frozen=True)
class BrokerPolicy:
    # Only explicit test injection; never a config/env/HTTP setting.
    allow_loopback_for_tests: bool=False

    def endpoint(self,url: object) -> BrokerEndpoint:
        if (not isinstance(url,str) or not 1<=len(url)<=256 or
            any(not 33<=ord(c)<=126 for c in url) or any(c in url for c in "\\?#@%")):
            raise ValueError("Use a local MQTT broker URL without credentials, path or query")
        if not re.fullmatch(r"mqtts?://(?:[0-9.]+|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?/?",url):
            raise ValueError("Use mqtt:// or mqtts:// and a literal private IP address")
        try:
            parts=urlsplit(url)
            address=ipaddress.ip_address(parts.hostname)
            port=parts.port
        except ValueError:
            raise ValueError("Invalid MQTT broker address or port") from None
        if not any(address.version==network.version and address in network for network in
                   (_PRIVATE+(_LOOPBACK if self.allow_loopback_for_tests else ()))):
            raise ValueError("MQTT broker must be a private LAN IP address")
        tls=parts.scheme=="mqtts"
        default=8883 if tls else 1883
        port=default if port is None else port
        if not 1<=port<=65535:
            raise ValueError("Invalid MQTT broker port")
        host=str(address)
        authority=f"[{host}]" if address.version==6 else host
        canonical=f"{parts.scheme}://{authority}"+(f":{port}" if port!=default else "")
        return BrokerEndpoint(canonical,host,port,tls)

@dataclass(frozen=True)
class BrokerSettings:
    enabled: bool=False
    url: str | None=None
    username: str | None=field(default=None,repr=False)
    password: str | None=field(default=None,repr=False)

    def public(self) -> dict:
        return {"enabled":self.enabled,"url":self.url,
                "has_credentials":self.username is not None and self.password is not None}

def _credentials(username: object,password: object) -> tuple[str | None,str | None]:
    if username is None and password is None:
        return None,None
    if (not isinstance(username,str) or not isinstance(password,str) or not 1<=len(username)<=128 or
        not 1<=len(password)<=256 or any(unicodedata.category(c) in {"Cc","Cs"} for c in username+password)):
        raise ValueError("Supply both valid MQTT credential fields or clear both")
    return username,password

def apply_broker_settings(previous: BrokerSettings,changes: dict,*,policy: BrokerPolicy=BrokerPolicy()) -> BrokerSettings:
    """Validate a write-only settings patch; never opens a connection.

    Omitted credential fields preserve the pair only when broker authority
    (including TLS) is unchanged. Explicit pair null clears both.
    """
    if not isinstance(changes,dict) or not set(changes)<={"enabled","url","username","password"}:
        raise ValueError("Invalid MQTT settings fields")
    enabled=changes.get("enabled",previous.enabled)
    raw=changes.get("url",previous.url)
    if type(enabled) is not bool:
        raise ValueError("Invalid MQTT enable setting")
    endpoint=policy.endpoint(raw) if raw is not None else None
    old_endpoint=policy.endpoint(previous.url) if previous.url is not None else None
    key=endpoint.key if endpoint else None
    old_key=old_endpoint.key if old_endpoint else None
    present={"username","password"}&changes.keys()
    if present:
        if present!={"username","password"}:
            raise ValueError("Supply both MQTT credential fields or clear both")
        username,password=_credentials(changes["username"],changes["password"])
    else:
        username,password=_credentials(previous.username,previous.password)
        if key!=old_key and username is not None:
            raise ValueError("Changing broker address or TLS requires replacing or clearing credentials")
    if endpoint is None and (enabled or username is not None or password is not None):
        raise ValueError("MQTT settings require a broker address")
    return BrokerSettings(enabled,endpoint.url if endpoint else None,username,password)

class _TrackedTLSContext(ssl.SSLContext):
    """Own handshake socket even if Paho fails before assigning Client.socket().

    Paho 2.2.0 creates SSLSocket and handshakes before exposing its socket;
    relying on collection after a failed certificate handshake emits an
    unclosed-socket warning. Track the public SSLContext.wrap_socket result.
    """
    wrapped: ssl.SSLSocket | None = None

    def wrap_socket(self, *args, **kwargs):
        self.wrapped=super().wrap_socket(*args,**kwargs)
        return self.wrapped


class PahoTransport:
    """One fresh MQTT v5 clean-start connection; manually driven, no retry thread.

    The caller must discard this object after each reconciliation. Timeout,
    failure, consent loss or negative PUBACK closes its socket without draining
    queued writes. A successful PUBACK is broker-level acknowledgement only.
    """

    def __init__(self,settings: BrokerSettings,installation_id: str,authorized: Callable[[],bool],*,
                 cleanup: bool=False,policy: BrokerPolicy=BrokerPolicy(),timeout: float=3,
                 budget: float=15,send_gate=None):
        if not _ID.fullmatch(installation_id) or not 0<timeout<=10 or not timeout<=budget<=60:
            raise ValueError("Invalid bounded MQTT transport configuration")
        valid=apply_broker_settings(BrokerSettings(),{"enabled":settings.enabled,"url":settings.url,
                                    "username":settings.username,"password":settings.password},policy=policy)
        if valid.url is None:
            raise ValueError("MQTT broker address required")
        self.endpoint=policy.endpoint(valid.url)
        self.broker_key=self.endpoint.key
        self._settings=valid
        self._authorized=authorized
        self._send_gate=send_gate if send_gate is not None else lambda: nullcontext(True)
        self._cleanup=cleanup
        self._timeout=timeout
        self._budget=budget
        self._deadline=0.
        self._started=False
        self._closed=False
        self._connected=False
        self._connected_reply=False
        self._acks={}
        self._client=None
        self._tls_context: _TrackedTLSContext | None=None
        self._topics=re.compile(
            rf"(?:homeassistant/sensor/wmr_{re.escape(installation_id)}_[a-z0-9][a-z0-9-]{{0,63}}_{_KINDS}/config|"
            rf"water_meter_reader/{re.escape(installation_id)}/[a-z0-9][a-z0-9-]{{0,63}}/{_KINDS})\Z")
        self.failure: str | None=None

    def _allowed(self) -> bool:
        return not self._closed and (self._settings.enabled or self._cleanup) and self._authorized() is True

    def _stop(self,reason: str) -> bool:
        self.failure=reason
        self.close()
        return False

    def close(self) -> None:
        """Abort transport, never call a loop that drains a previous generation."""
        self._closed=True
        self._connected=False
        client,self._client=self._client,None

        sock=client.socket() if client is not None else None
        context,self._tls_context=self._tls_context,None
        wrapped=context.wrapped if context is not None else None
        # The TLS handshake may fail before Client.socket() is assigned.
        for item in (sock,wrapped if wrapped is not sock else None):
            if item is not None:
                try:
                    item.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    item.close()
                except OSError:
                    pass
        # No background thread, reconnect, wait_for_publish, disconnect
        # drain or reuse. Broker session expiry is zero; already received
        # packets cannot be recalled.

    def __enter__(self) -> PahoTransport:
        return self

    def __exit__(self,*args) -> None:
        self.close()

    def _loop_until(self,predicate: Callable[[],bool]) -> bool:
        deadline=min(self._deadline,time.monotonic()+self._timeout)
        while not predicate():
            remaining=deadline-time.monotonic()
            if remaining<=0 or not self._allowed() or self._client is None:
                return False
            if self._client.loop(timeout=min(.1,remaining))!=0:
                return False
        return self._allowed()

    def connect(self) -> bool:
        if self._started:
            return self._connected and self._allowed()
        self._started=True
        if not self._allowed():
            return self._stop("unauthorized")
        self._deadline=time.monotonic()+self._budget
        try:
            from paho.mqtt import client as mqtt
            # Paho 2.2.0 may use mqtt_proxy environmental/default SOCKS proxies
            # when the optional PySocks package is importable. Fail closed,
            # rather than changing global environment or touching proxy settings.
            if hasattr(mqtt,"socks") is False or mqtt.socks is not None:
                return self._stop("proxy_support_not_allowed")
            client=mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                               client_id="wmr-"+secrets.token_hex(8),protocol=mqtt.MQTTv5,
                               reconnect_on_failure=False)
            self._client=client
            client.disable_logger()
            client.connect_timeout=self._timeout
            client.max_inflight_messages_set(1)
            client.max_queued_messages_set(1)
            if self._settings.username is not None:
                client.username_pw_set(self._settings.username,self._settings.password)
            if self.endpoint.tls:
                context=_TrackedTLSContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_default_certs(ssl.Purpose.SERVER_AUTH)
                context.minimum_version=ssl.TLSVersion.TLSv1_2
                self._tls_context=context
                client.tls_set_context(context)
            def on_connect(_client,_userdata,flags,reason,_properties):
                self._connected_reply=True
                self._connected=not reason.is_failure and not flags.session_present
            def on_publish(_client,_userdata,mid,reason,_properties):
                self._acks[mid]=not reason.is_failure
            def on_disconnect(*_args):
                self._connected=False
            client.on_connect=on_connect
            client.on_publish=on_publish
            client.on_disconnect=on_disconnect
            properties=mqtt.Properties(mqtt.PacketTypes.CONNECT)
            properties.SessionExpiryInterval=0
            properties.ReceiveMaximum=1
            properties.MaximumPacketSize=8192
            if not self._allowed():
                return self._stop("unauthorized")
            if client.connect(self.endpoint.host,self.endpoint.port,keepalive=20,
                              clean_start=True,properties=properties)!=0:
                return self._stop("connect_failed")
            if not self._loop_until(lambda:self._connected_reply) or not self._connected:
                return self._stop("connect_failed")
            return True
        except (OSError,ValueError,RuntimeError,ImportError):
            return self._stop("connect_failed")

    def publish(self,topic:str,payload:str,*,qos:int,retain:bool) -> bool:
        if (type(qos) is not int or qos!=1 or retain is not True or not isinstance(topic,str) or
            not self._topics.fullmatch(topic) or not isinstance(payload,str) or len(payload.encode("utf-8"))>8192):
            return self._stop("invalid_publish")
        if (not self._allowed() or not self._connected or self._client is None or
            time.monotonic()>=self._deadline or (not self._settings.enabled and payload!="")):
            return self._stop("unauthorized_or_expired")
        try:
            # Paho 2.2.0 without a thread or external-loop callback calls
            # loop_write inline from publish. Its connected socket must be
            # nonblocking. If the packet cannot be fully handed off, abort;
            # never drain a remaining old-generation packet after this gate.
            sent=False
            with self._send_gate() as authorized:
                sock=self._client.socket()
                if (authorized is True and not self._closed and self._connected and
                    sock is not None and sock.gettimeout()==0.0 and not self._client.want_write() and
                    time.monotonic()<self._deadline):
                    self._acks.clear()
                    info=self._client.publish(topic,payload,qos=1,retain=True)
                    sent=info.rc==0 and not self._client.want_write()
            if not sent or not self._loop_until(lambda:info.mid in self._acks):
                return self._stop("delivery_uncertain")
            if self._acks[info.mid] is not True or not info.is_published():
                return self._stop("publish_rejected")
            return True
        except (OSError,ValueError,RuntimeError):
            return self._stop("delivery_uncertain")

def reconcile_local(settings:BrokerSettings,reconciler:MqttReconciler,load:Callable[[],OutputSnapshot],*,
                    refresh:bool=False,policy:BrokerPolicy=BrokerPolicy(),timeout:float=3,budget:float=15,send_gate=None) -> ReconcileResult:
    """Worker-only entry point: lazy client, explicit opt-in/current authorization.

    Reconciler independently checks eligible meters or exact pending cleanup
    before connect. No transport is retained beyond this single reconciliation.
    """
    snapshot=load()
    if settings.url is None:
        return ReconcileResult("disabled" if not settings.enabled else "unauthorized",
                               cleanup_pending=reconciler.journal.count_other(reconciler.installation,None))
    endpoint=policy.endpoint(settings.url)
    if (snapshot.authorized_broker!=endpoint.key or snapshot.enabled!=settings.enabled):
        status="disabled" if not settings.enabled and not snapshot.enabled and snapshot.authorized_broker is None else "unauthorized"
        return ReconcileResult(status,cleanup_pending=reconciler.journal.count_other(reconciler.installation,None))
    def authorized():
        return load()==snapshot
    with PahoTransport(settings,reconciler.installation,authorized,cleanup=snapshot.cleanup_authorized,
                       policy=policy,timeout=timeout,budget=budget,
                       send_gate=(lambda:send_gate(snapshot)) if send_gate is not None else None) as transport:
        return reconciler.reconcile(transport,load,refresh=refresh)
