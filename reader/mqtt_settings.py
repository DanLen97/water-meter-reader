"""Private singleton MQTT settings, revision CAS, and network-free HTTP router.

Additive table; does not change application schema user_version or accepted
history. The outbound worker independently loads committed current settings.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass,field
import os
from pathlib import Path
import sqlite3
from threading import Lock
from uuid import uuid4

from fastapi import APIRouter,HTTPException,Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .mqtt_output import ReconcileResult
from .mqtt_transport import BrokerSettings,BrokerPolicy,apply_broker_settings
from .security import check_request,json_body

_MAX_REVISION=2**53-1
_STATUS=frozenset(("ready","offline","delivery_uncertain","blocked","unauthorized","superseded","disabled"))

class MqttSettingsConflict(ValueError):
    pass

@dataclass(frozen=True)
class PrivateMqttSnapshot:
    installation_id: str
    revision: int
    settings: BrokerSettings=field(repr=False)
    broker_key: str | None=None
    cleanup_authorized: bool=False

class MqttSettingsStore:
    """One local private settings row and current-process worker status.

    Credential pairs are private DB fields, never public DTOs. Public data
    contains safe settings and known cleanup count, not journal topics or
    account identity. Last-delivery status starts unknown on process restart.
    """
    def __init__(self,path: Path|str,*,policy:BrokerPolicy=BrokerPolicy()):
        self.path=Path(path)
        self.policy=policy
        self._lock=Lock()
        self._worker_revision=None
        self._worker_result=None

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=5)
        db.row_factory=sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True,exist_ok=True)
        try:
            f=os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            pass
        else:
            os.close(f)
        if os.name=="posix":
            os.chmod(self.path,0o600)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS mqtt_settings (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                installation_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=0),
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                url TEXT, username TEXT, password TEXT,
                cleanup_authorized INTEGER NOT NULL CHECK(cleanup_authorized IN (0,1)),
                CHECK((username IS NULL)=(password IS NULL)),
                CHECK(enabled=0 OR url IS NOT NULL),
                CHECK(url IS NOT NULL OR (username IS NULL AND password IS NULL))
            )""")
            db.execute("INSERT OR IGNORE INTO mqtt_settings VALUES (1,?,0,0,NULL,NULL,NULL,0)",(str(uuid4()),))

    def _private(self,db) -> PrivateMqttSnapshot:
        row=db.execute("SELECT * FROM mqtt_settings WHERE singleton=1").fetchone()
        if row is None:
            raise RuntimeError("MQTT settings not initialized")
        settings=apply_broker_settings(BrokerSettings(),{"enabled":bool(row["enabled"]),"url":row["url"],
                                        "username":row["username"],"password":row["password"]},policy=self.policy)
        key=self.policy.endpoint(settings.url).key if settings.url else None
        return PrivateMqttSnapshot(row["installation_id"],row["revision"],settings,key,bool(row["cleanup_authorized"]))

    def private_snapshot(self,connection=None) -> PrivateMqttSnapshot:
        """Read current committed settings; caller may own a read transaction."""
        if connection is not None:
            return self._private(connection)
        with self.connect() as db:
            return self._private(db)

    def _known_pending(self,db,snapshot:PrivateMqttSnapshot) -> int:
        # Journal is separately initialized by the output worker; never
        # initialize transport or infer an active broker from a settings GET.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mqtt_owned'").fetchone() is None:
            return 0
        if not snapshot.settings.enabled or snapshot.broker_key is None:
            return db.execute("SELECT count(*) FROM mqtt_owned WHERE installation=?",(snapshot.installation_id,)).fetchone()[0]
        return db.execute("SELECT count(*) FROM mqtt_owned WHERE installation=? AND broker<>?",
                          (snapshot.installation_id,snapshot.broker_key)).fetchone()[0]

    def _public(self,db,snapshot:PrivateMqttSnapshot) -> dict:
        pending=self._known_pending(db,snapshot)
        with self._lock:
            result=self._worker_result if self._worker_revision==snapshot.revision else None
        # While enabled same-broker exclusion cleanup count may additionally
        # be known by worker. Before first reconciliation status is pending.
        if result is not None:
            pending=max(pending,result.cleanup_pending)
        if not snapshot.settings.enabled:
            status="cleanup_pending" if pending else "disabled"
        elif result is None or result.status=="superseded":
            status="pending"
        elif result.status=="ready" and result.published==0:
            status="pending"  # no proof that a network connection was needed
        else:
            status=result.status
        return {"revision":snapshot.revision,**snapshot.settings.public(),
                "cleanup_pending":pending,"status":status}

    def public(self) -> dict:
        with self.connect() as db:
            db.execute("BEGIN")
            return self._public(db,self._private(db))

    def patch(self,expected_revision:int,changes:dict) -> dict:
        if type(expected_revision) is not int or not 0<=expected_revision<=_MAX_REVISION:
            raise ValueError("Invalid MQTT settings revision")
        if not isinstance(changes,dict) or not changes:
            raise ValueError("No MQTT settings fields")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old=self._private(db)
            if old.revision!=expected_revision:
                raise MqttSettingsConflict("MQTT settings changed; reload and review")
            settings=apply_broker_settings(old.settings,changes,policy=self.policy)
            key=self.policy.endpoint(settings.url).key if settings.url else None
            changed_authority=key!=old.broker_key
            changed_credentials=(settings.username,settings.password)!=(old.settings.username,old.settings.password)
            if old.settings.enabled and (changed_authority or changed_credentials) and "enabled" not in changes:
                raise ValueError("Explicitly confirm enable or disable when changing broker or credentials")
            if settings==old.settings:
                return self._public(db,old)
            if old.revision>=_MAX_REVISION:
                raise MqttSettingsConflict("MQTT settings revision exhausted")
            # Global enable explicitly authorizes same-broker MQTT work and
            # cleanup of included/excluded meters. Disabling an enabled config
            # keeps only its existing broker cleanup authority; changing the
            # endpoint/credentials while disabled revokes old cleanup ability.
            cleanup=bool(settings.enabled or (
                (old.settings.enabled or old.cleanup_authorized) and
                key is not None and not changed_authority and not changed_credentials))
            db.execute("""UPDATE mqtt_settings
                SET revision=?,enabled=?,url=?,username=?,password=?,cleanup_authorized=?
                WHERE singleton=1 AND revision=?""",(old.revision+1,int(settings.enabled),settings.url,
                settings.username,settings.password,int(cleanup),old.revision))
            return self._public(db,self._private(db))

    def record_worker_result(self,expected_revision:int,result:ReconcileResult) -> bool:
        """Safe local status only; stale configuration result never shown."""
        if (type(expected_revision) is not int or result.status not in _STATUS or
            type(result.published) is not int or result.published<0 or
            type(result.cleanup_pending) is not int or result.cleanup_pending<0):
            return False
        if self.private_snapshot().revision!=expected_revision:
            return False
        with self._lock:
            if self._worker_revision==expected_revision and self._worker_result is not None:
                # A no-op cycle needn't erase previously verified delivery on
                # same settings. But offline/error and changed rev do.
                if (result.status=="ready" and result.published==0 and
                    self._worker_result.status=="ready" and self._worker_result.published>0):
                    result=ReconcileResult("ready",self._worker_result.published,result.cleanup_pending)
            self._worker_revision=expected_revision
            self._worker_result=ReconcileResult(result.status,result.published,result.cleanup_pending)
        return True

def mqtt_settings_router(store:MqttSettingsStore,*,explicit_hosts:frozenset[str]=frozenset()) -> APIRouter:
    """Mount under existing application middleware/lifespan; no network calls."""
    router=APIRouter()
    @router.get("/api/v1/home-assistant")
    async def get_settings(request:Request):
        check_request(request,explicit_hosts)
        return JSONResponse(await run_in_threadpool(store.public),headers={"Cache-Control":"no-store"})

    @router.patch("/api/v1/home-assistant")
    async def update_settings(request:Request):
        check_request(request,explicit_hosts)
        data=await json_body(request,maximum_bytes=4096)
        if not isinstance(data,dict) or "expected_revision" not in data:
            raise HTTPException(422,"MQTT settings revision is required")
        expected=data["expected_revision"]
        changes={k:v for k,v in data.items() if k!="expected_revision"}
        try:
            result=await run_in_threadpool(store.patch,expected,changes)
        except MqttSettingsConflict:
            raise HTTPException(409,"MQTT settings changed; reload and review") from None
        except ValueError:
            # Never include credentials, URL input or lower-layer exception.
            raise HTTPException(422,"Invalid MQTT settings; review broker, credentials and opt-in") from None
        return JSONResponse(result,headers={"Cache-Control":"no-store"})
    return router
