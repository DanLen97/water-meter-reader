"""Bounded five-field wall-clock sampling for optional training examples.

This never drives acquisition. A regular attempt can use the most recent
scheduled minute in the preceding 30 minutes, provided its capture time is
inside the schedule's permitted hours and calendar days.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_CRON = "*/30 4-21 * * *"
DEFAULT_TIMEZONE = "local"
MAX_CRON_CHARS = 128
MAX_ZONE_CHARS = 64
WINDOW_MINUTES = 30
MINUTE_MS = 60_000
_ZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*\Z")
_PART = re.compile(r"(\*|[0-9]{1,2}(?:-[0-9]{1,2})?)(?:/([0-9]{1,2}))?\Z")


def _field(text, low, high):
    values = set()
    for part in text.split(","):
        match = _PART.fullmatch(part)
        if match is None:
            raise ValueError("Invalid training schedule field")
        base, stride = match.groups()
        step = int(stride) if stride else 1
        if not 1 <= step <= high-low+1:
            raise ValueError("Training schedule step out of range")
        if base == "*":
            first, last = low, high
        elif "-" in base:
            first, last = map(int, base.split("-"))
        else:
            first = last = int(base)
            if stride:
                raise ValueError("Use a wildcard or range with training schedule steps")
        if not low <= first <= last <= high:
            raise ValueError("Training schedule value out of range")
        values.update(range(first, last+1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset
    any_day: bool
    any_weekday: bool

    def matches_day(self, day):
        if day.month not in self.months:
            return False
        dom = day.day in self.days
        dow = (day.weekday()+1)%7 in self.weekdays
        # Standard cron DOM/DOW rule: when both are restricted, either one.
        return (dom and dow) if self.any_day or self.any_weekday else (dom or dow)

    def permits(self, local):
        return local.hour in self.hours and self.matches_day(local.date())

    def matches(self, local):
        return self.permits(local) and local.minute in self.minutes


@lru_cache(maxsize=256)
def _parse_cron(expression):
    minute, hour, day, month, weekday = expression.split(" ")
    days = _field(day,1,31)
    weekdays = frozenset(v%7 for v in _field(weekday,0,7))
    return Cron(_field(minute,0,59),_field(hour,0,23),days,_field(month,1,12),weekdays,
                day.startswith("*"),weekday.startswith("*"))


def validate_cron(expression):
    if type(expression) is not str or not 1 <= len(expression) <= MAX_CRON_CHARS or not expression.isascii():
        raise ValueError("Training schedule requires five numeric cron fields")
    if not re.fullmatch(r"[0-9*,/\- ]+",expression):
        raise ValueError("Training schedule requires five numeric cron fields")
    normalized = " ".join(expression.split())
    if len(normalized.split(" ")) != 5:
        raise ValueError("Training schedule requires five numeric cron fields")
    _parse_cron(normalized)
    return normalized


@lru_cache(maxsize=128)
def _zone(name):
    if name == "local":
        return None  # The host/container's configured local timezone, including DST.
    if name == "UTC":
        return timezone.utc  # Works even on a Windows machine without IANA data.
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError,ValueError):
        raise ValueError("Unknown training timezone; use local, UTC or an IANA timezone") from None


def validate_timezone(name):
    if type(name) is not str or not 1 <= len(name) <= MAX_ZONE_CHARS or not _ZONE.fullmatch(name):
        raise ValueError("Training timezone must be local, UTC or an IANA timezone")
    _zone(name)
    return name


def _local(ms, zone):
    return datetime.fromtimestamp(ms/1000,timezone.utc).astimezone(zone)


def training_slot(expression,zone_name,started_ms,*,capture_times=()):
    """UTC identity of a scheduled minute, or None. No catch-up outside allowed hours."""
    try:
        if type(started_ms) is not int or started_ms < 0:
            return None
        cron = _parse_cron(validate_cron(expression));zone = _zone(validate_timezone(zone_name))
        # Whole-burst closure: do not collect nighttime frames in a daytime group.
        if not cron.permits(_local(started_ms,zone)):
            return None
        if any(type(ms) is not int or ms < 0 or not cron.permits(_local(ms,zone)) for ms in capture_times):
            return None
        base = started_ms//MINUTE_MS*MINUTE_MS
        # Real elapsed minutes work across DST: skipped wall-clock times never
        # occur, repeated wall-clock times have distinct UTC identities.
        for i in range(WINDOW_MINUTES):
            slot = base-i*MINUTE_MS
            if slot < 0:
                break
            if cron.matches(_local(slot,zone)):
                return slot
    except (ValueError,TypeError,OverflowError,OSError):
        pass
    return None


def _candidate_instants(local,zone):
    """Round-trip local calendar candidates; exclude nonexistent DST minutes."""
    if zone is None:
        for isdst in (-1,0,1):
            try:
                ts=time.mktime((*local.timetuple()[:8],isdst))
                if datetime.fromtimestamp(ts).replace(second=0,microsecond=0)==local:
                    yield int(ts)*1000
            except (ValueError,OverflowError,OSError):
                continue
    else:
        for fold in (0,1):
            ts=local.replace(tzinfo=zone,fold=fold).timestamp()
            if _local(int(ts)*1000,zone).replace(tzinfo=None)==local:
                yield int(ts)*1000


def next_training_time(expression,zone_name,now_ms,*,after_slot=None):
    """Next cron occurrence as local ISO time, bounded to eight calendar years.

    Chosen calendar dates are cheap to scan, even for an impossible date rule.
    Only eligible local times are converted. The preview is never a guarantee
    that a normal measurement will run or be retained in that window.
    """
    try:
        cron=_parse_cron(validate_cron(expression));zone=_zone(validate_timezone(zone_name))
        if after_slot is not None:now_ms=max(now_ms,after_slot)
        local_now=_local(now_ms,zone)
        for i in range(8*366+1):
            day=local_now.date()+timedelta(days=i)
            if not cron.matches_day(day):continue
            candidates=[]
            for hour in sorted(cron.hours):
                for minute in sorted(cron.minutes):
                    local=datetime(day.year,day.month,day.day,hour,minute)
                    candidates.extend(t for t in _candidate_instants(local,zone) if t>now_ms)
            if candidates:
                return _local(min(candidates),zone).isoformat(timespec="minutes")
    except (ValueError,TypeError,OverflowError,OSError):
        pass
    return None
