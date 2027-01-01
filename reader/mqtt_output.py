"""Optional MQTT output reconciliation (no real transport or credentials).

The application adapter must supply only durable ACCEPTED events, not current
manual baseline, tentative OCR or rejected candidates. A single worker owns
this journal and clean transport generation. No socket/client implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import sqlite3
from threading import Lock
from typing import Callable, Protocol

KINDS=("water","quality","last_valid","status","errors")
_MAX_ML=2**63-1
_ID=re.compile("[a-z0-9][a-z0-9-]{0,63}\\Z")
_STATUSES=frozenset(("waiting","accepted","rejected","uncertain","paused","error","offline","unconfigured","running","disabled"))
_QUALITIES=frozenset(("unknown","good","uncertain","rejected"))

@dataclass(frozen=True)
class AcceptedObservation:
    event_sequence: int          # durable accepted event sequence, never attempt id
    raw_ml: int                   # exact physical dial/roller display
    observed_at: datetime         # capture time UTC-aware
    reset_at: datetime | None=None # explicitly reviewed baseline reset preceding this reading

@dataclass(frozen=True)
class MeterOutput:
    meter_id: str
    name: str
    included: bool=False
    calibrated: bool=False
    demo: bool=False
    latest_accepted: AcceptedObservation | None=None
    status: str="waiting"
    quality: str="unknown"
    error_count: int=0
    publication_allowed: bool=True  # false protects prior valid topics; no new publication
    configuration_revision: int=0
    source_revision: int | None=None
    acquisition_revision: str | None=None

@dataclass(frozen=True)
class OutputSnapshot:
    generation: int              # authoritative monotonic generation of state/settings
    enabled: bool=False
    authorized_broker: str | None=None # opaque authorized endpoint+security/namespace key, no credentials
    cleanup_authorized: bool=False     # explicit retained cleanup authorization for SAME broker
    meters: tuple[MeterOutput,...]=()

@dataclass(frozen=True)
class ReconcileResult:
    status: str
    published: int=0
    cleanup_pending: int=0
    blocked_meters: tuple[str,...]=()  # stable IDs only, no credentials

class MqttTransport(Protocol):
    broker_key: str
    def connect(self) -> bool:
        """True only when connected to the expected authorized identity."""
    def publish(self, topic: str, payload: str, *, qos: int, retain: bool) -> bool:
        """True only after corresponding PUBACK, False on uncertain/failure."""

def _valid_id(value: str) -> bool:
    return isinstance(value,str) and _ID.fullmatch(value) is not None

def _volume(value: int) -> str:
    if type(value) is not int or not 0<=value<=_MAX_ML:
        raise ValueError("Invalid accepted physical display")
    return f"{value//1000000}.{value%1000000:06d}"

def _event_key(event: AcceptedObservation) -> tuple[int,int,str,str|None]:
    if (type(event.event_sequence) is not int or not 1<=event.event_sequence<=_MAX_ML or
        not isinstance(event.observed_at,datetime) or event.observed_at.utcoffset() is None):
        raise ValueError("Invalid accepted observation identity/time")
    _volume(event.raw_ml)
    reset=event.reset_at
    if reset is not None and (not isinstance(reset,datetime) or reset.utcoffset() is None or reset>=event.observed_at):
        raise ValueError("Invalid accepted baseline-reset time")
    return (event.event_sequence,event.raw_ml,event.observed_at.astimezone(timezone.utc).isoformat(),
            reset.astimezone(timezone.utc).isoformat() if reset is not None else None)

class OutputJournal:
    """Durable attempted ownership and ACK hashes, kept separately from history.

    Persist ownership BEFORE sending, even if PUBACK is lost. Persist the
    highest accepted event used for output BEFORE measurement publish to
    prevent accidental older/reversed physical readings after uncertain delivery.
    Single worker only, not a distributed client lock.
    """
    def __init__(self,path: str):
        self.db=sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS mqtt_owned (
              installation TEXT NOT NULL, broker TEXT NOT NULL, topic TEXT NOT NULL,
              ack_hash TEXT, PRIMARY KEY(installation,broker,topic)
            );
            CREATE TABLE IF NOT EXISTS mqtt_event_floor (
              installation TEXT NOT NULL, meter TEXT NOT NULL,
              event_sequence INTEGER NOT NULL,total_ml INTEGER NOT NULL,observed_at TEXT NOT NULL,
              PRIMARY KEY(installation,meter)
            );
            CREATE TABLE IF NOT EXISTS mqtt_raw_event_floor (
              installation TEXT NOT NULL, meter TEXT NOT NULL,
              event_sequence INTEGER NOT NULL,raw_ml INTEGER NOT NULL,observed_at TEXT NOT NULL,
              reset_at TEXT, PRIMARY KEY(installation,meter)
            );
        """)
        self.db.commit()
    def close(self) -> None:
        self.db.close()
    def owned(self,installation: str,broker: str) -> dict[str,str | None]:
        return dict(self.db.execute("SELECT topic,ack_hash FROM mqtt_owned WHERE installation=? AND broker=?",(installation,broker)))
    def count_other(self,installation: str,broker: str|None) -> int:
        return self.db.execute("SELECT count(*) FROM mqtt_owned WHERE installation=? AND (? IS NULL OR broker<>?)",
                              (installation,broker,broker)).fetchone()[0]
    def invalidate_acknowledgements(self,installation: str,broker: str) -> None:
        """One refresh generation; durable pending ACKs survive partial send."""
        with self.db:
            self.db.execute("UPDATE mqtt_owned SET ack_hash=NULL WHERE installation=? AND broker=?",(installation,broker))
    def reserve(self,installation: str,broker: str,topic: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO mqtt_owned VALUES (?,?,?,NULL) ON CONFLICT(installation,broker,topic) DO UPDATE SET ack_hash=NULL",
                            (installation,broker,topic))
    def acknowledge(self,installation: str,broker: str,topic: str,payload: str) -> None:
        with self.db:
            if payload=="":
                self.db.execute("DELETE FROM mqtt_owned WHERE installation=? AND broker=? AND topic=?",(installation,broker,topic))
            else:
                self.db.execute("UPDATE mqtt_owned SET ack_hash=? WHERE installation=? AND broker=? AND topic=?",
                                (sha256(payload.encode()).hexdigest(),installation,broker,topic))
    def has_event(self,installation: str,meter: str) -> bool:
        return any(self.db.execute(f"SELECT 1 FROM {table} WHERE installation=? AND meter=?",
                       (installation,meter)).fetchone() is not None
                   for table in ("mqtt_event_floor","mqtt_raw_event_floor"))
    def allow_event(self,installation: str,meter: str,event: AcceptedObservation) -> bool:
        key=_event_key(event)
        stamp=event.observed_at.astimezone(timezone.utc)
        # A previous-version cumulative value is not a comparable physical
        # reading. Keep its replay/time fence but never reuse its numeric value.
        previous=self.db.execute("SELECT event_sequence,observed_at FROM mqtt_event_floor WHERE installation=? AND meter=?",
                               (installation,meter)).fetchone()
        if previous is not None and (key[0]<=previous[0] or stamp<=datetime.fromisoformat(previous[1])):return False
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mqtt_raw_upgrade_cutoff'").fetchone():
            cutoff=self.db.execute("SELECT event_sequence,observed_at_ms FROM mqtt_raw_upgrade_cutoff WHERE meter=?",(meter,)).fetchone()
            if cutoff is not None:
                from datetime import timedelta
                cutoff_time=datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=cutoff[1])
                if key[0]<=cutoff[0] or stamp<=cutoff_time:return False
        old=self.db.execute("SELECT event_sequence,raw_ml,observed_at,reset_at FROM mqtt_raw_event_floor WHERE installation=? AND meter=?",
                            (installation,meter)).fetchone()
        if old is not None:
            if key[0]<old[0] or (key[0]==old[0] and key!=old):return False
            if key[0]>old[0]:
                before=datetime.fromisoformat(old[2])
                if stamp<=before:return False
                if key[1]<old[1] and (event.reset_at is None or event.reset_at<=before):return False
        with self.db:
            self.db.execute("INSERT INTO mqtt_raw_event_floor VALUES (?,?,?,?,?,?) ON CONFLICT(installation,meter) DO UPDATE SET event_sequence=excluded.event_sequence,raw_ml=excluded.raw_ml,observed_at=excluded.observed_at,reset_at=excluded.reset_at",
                            (installation,meter,*key))
        return True

def meter_topic(installation: str,meter_id: str,kind: str,config: bool=False) -> str:
    """Exact owned topic identity shared by reconciliation and local deletion guard."""
    uid=f"wmr_{installation}_{meter_id}_{kind}"
    return f"homeassistant/sensor/{uid}/config" if config else f"water_meter_reader/{installation}/{meter_id}/{kind}"


class MqttReconciler:
    """Serial, snapshot-driven output. No queued historical values.

    Snapshot must be re-read after reconnect and immediately before each
    attempted write; callers serialize transport and state generations. A
    write already in flight cannot be recalled by disable; stop and schedule
    cleanup when the next snapshot changes.
    """
    def __init__(self,installation_id: str,journal: OutputJournal):
        if not _valid_id(installation_id):
            raise ValueError("Unsafe installation identity")
        self.installation=installation_id
        self.journal=journal
        self._lock=Lock()

    def _topic(self,meter_id: str,kind: str,config: bool=False) -> str:
        return meter_topic(self.installation,meter_id,kind,config)

    def _desired(self,meter: MeterOutput) -> dict[str,str]:
        result={}
        for kind,name in zip(KINDS,("Water","Quality","Last valid","Status","Error count")):
            uid=f"wmr_{self.installation}_{meter.meter_id}_{kind}"
            config={"name":name,"unique_id":uid,"state_topic":self._topic(meter.meter_id,kind),"qos":1,
                    "device":{"identifiers":[f"wmr_{self.installation}_{meter.meter_id}"],"name":meter.name,
                              "manufacturer":"Water Meter Reader"}}
            if kind=="water":
                config.update(device_class="water",state_class="total_increasing",unit_of_measurement="m³")
            else:
                config["entity_category"]="diagnostic"
                if kind=="last_valid":
                    config["device_class"]="timestamp"
            result[self._topic(meter.meter_id,kind,True)]=json.dumps(config,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        result[self._topic(meter.meter_id,"quality")]=meter.quality
        result[self._topic(meter.meter_id,"status")]=meter.status
        result[self._topic(meter.meter_id,"errors")]=str(meter.error_count)
        if meter.latest_accepted is not None:
            _,raw,stamp,_=_event_key(meter.latest_accepted)
            result[self._topic(meter.meter_id,"water")]=_volume(raw)
            result[self._topic(meter.meter_id,"last_valid")]=stamp
        return result

    def reconcile(self,transport: MqttTransport,load: Callable[[],OutputSnapshot],*,refresh: bool=False) -> ReconcileResult:
        """One reconciliation; refresh=True only on new connection/HA birth.

        The caller must not let MQTT library buffers outlive this generation.
        No retry on stale generation, lost ACK or transport timeout; invoke a
        new reconciliation with fresh authoritative settings and latest events.
        """
        with self._lock:
            snapshot=load()
            broker=snapshot.authorized_broker
            if (type(snapshot.generation) is not int or snapshot.generation<0 or type(snapshot.enabled) is not bool or
                type(snapshot.cleanup_authorized) is not bool):
                raise ValueError("Invalid output snapshot")
            if broker is None:
                return ReconcileResult("disabled" if not snapshot.enabled else "unauthorized",
                                       cleanup_pending=self.journal.count_other(self.installation,None))
            if not isinstance(broker,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}",broker):
                raise ValueError("Broker identity must be opaque, not URL or credentials")
            own=self.journal.owned(self.installation,broker)
            other=self.journal.count_other(self.installation,broker)
            if transport.broker_key!=broker:
                return ReconcileResult("unauthorized",cleanup_pending=len(own)+other)
            if not snapshot.enabled and not snapshot.cleanup_authorized:
                return ReconcileResult("disabled",cleanup_pending=len(own)+other)

            desired={}
            blocked=[]
            protected=set()
            ids=set()
            if snapshot.enabled:
                # Validation first: inconsistent/invalid event cannot generate
                # a partially destructive plan. Other good meters remain independent.
                for meter in snapshot.meters:
                    if not _valid_id(meter.meter_id) or meter.meter_id in ids:
                        raise ValueError("Invalid/duplicate meter identity")
                    ids.add(meter.meter_id)
                    if any(type(v) is not bool for v in (meter.included,meter.calibrated,meter.demo,meter.publication_allowed)):
                        raise ValueError("Invalid inclusion flags")
                    if not meter.included:
                        continue
                    if meter.demo or not meter.calibrated or not meter.publication_allowed:
                        if not meter.demo and not meter.publication_allowed:
                            blocked.append(meter.meter_id)
                        protected.update(self._topic(meter.meter_id,k,c) for k in KINDS for c in (False,True))
                        continue
                    if (not isinstance(meter.name,str) or not 1<=len(meter.name)<=160 or
                        meter.status not in _STATUSES or meter.quality not in _QUALITIES or
                        type(meter.error_count) is not int or not 0<=meter.error_count<=_MAX_ML):
                        raise ValueError("Invalid diagnostic fields")
                    missing_known=(meter.latest_accepted is None and self.journal.has_event(self.installation,meter.meter_id))
                    stale_event=(meter.latest_accepted is not None and not self.journal.allow_event(self.installation,meter.meter_id,meter.latest_accepted))
                    if missing_known or stale_event:
                        blocked.append(meter.meter_id)
                        # Stale event never deletes/replaces retained valid state.
                        protected.update(self._topic(meter.meter_id,k,c) for k in KINDS for c in (False,True))
                        continue
                    desired.update(self._desired(meter))
            stale=set(own)-desired.keys()-protected
            pending=len(stale)+other
            if stale and not snapshot.cleanup_authorized:
                # No deletion without permission; permitted other desired work
                # can continue, but stale broker entities remain pending.
                stale=set()
            # Tombstones unload configs first, then clear retained state.
            sends=[(t,"") for t in sorted(stale,key=lambda t:(not t.endswith("/config"),t))]
            sends.extend((t,p) for t,p in sorted(desired.items(),key=lambda x:(not x[0].endswith("/config"),x[0]))
                         if refresh or own.get(t)!=sha256(p.encode()).hexdigest())
            if not sends:
                return ReconcileResult("blocked" if blocked else ("disabled" if not snapshot.enabled else "ready"),
                                       cleanup_pending=pending,blocked_meters=tuple(blocked))
            count=0
            try:
                if load()!=snapshot:
                    return ReconcileResult("superseded",cleanup_pending=pending,blocked_meters=tuple(blocked))
                if transport.connect() is not True:
                    return ReconcileResult("offline",cleanup_pending=pending,blocked_meters=tuple(blocked))
                for topic,payload in sends:
                    if load()!=snapshot or transport.broker_key!=broker:
                        return ReconcileResult("superseded",count,pending,tuple(blocked))
                    self.journal.reserve(self.installation,broker,topic)
                    if load()!=snapshot or transport.broker_key!=broker:
                        return ReconcileResult("superseded",count,pending,tuple(blocked))
                    if transport.publish(topic,payload,qos=1,retain=True) is not True:
                        return ReconcileResult("delivery_uncertain",count,pending,tuple(blocked))
                    self.journal.acknowledge(self.installation,broker,topic,payload)
                    count+=1
                    if not payload:
                        pending-=1
                status="superseded" if load()!=snapshot else ("blocked" if blocked else ("ready" if snapshot.enabled else "disabled"))
                return ReconcileResult(status,count,pending,tuple(blocked))
            except (ConnectionError,TimeoutError):
                return ReconcileResult("delivery_uncertain",count,pending,tuple(blocked))
