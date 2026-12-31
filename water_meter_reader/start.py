"""HA Supervisor startup: initialize only owned SQLite paths, then drop privileges.

No network, shell, dependencies, recursive chmod/chown, or Supervisor API.
"""
import ctypes
import json
import os
import re
import stat
import sys

READER_UID = READER_GID = 10001
DB_NAME = "reader.sqlite3"
MAX_OPTIONS = 16384


def _regular(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid private data file")
    return info


def model_digest(directory):
    try:
        fd = os.open("options.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd,"rb") as stream:
        if _regular(stream.fileno()).st_size > MAX_OPTIONS:
            raise ValueError("App options too large")
        raw = stream.read(MAX_OPTIONS+1)
    if len(raw) > MAX_OPTIONS:
        raise ValueError("App options too large")
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError("Duplicate app option")
            result[key]=value
        return result
    options=json.loads(raw,object_pairs_hook=unique)
    if not isinstance(options,dict) or set(options)-{"model_manifest_sha256"}:
        raise ValueError("Invalid app options")
    value=options.get("model_manifest_sha256","")
    if not isinstance(value,str) or (value and not re.fullmatch(r"[0-9a-f]{64}",value)):
        raise ValueError("Invalid model manifest SHA-256")
    return value


def prepare_data():
    # Supervisor's private /data mount is initially root-owned. Do not follow
    # links, traverse unknown files, or change the separate read-only model dir.
    directory=os.open("/data",os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        digest=model_digest(directory)
        os.fchown(directory,READER_UID,READER_GID)
        os.fchmod(directory,0o700)
        for name in (DB_NAME,DB_NAME+"-wal",DB_NAME+"-shm",DB_NAME+"-journal"):
            try:
                fd=os.open(name,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=directory)
            except FileNotFoundError:
                continue
            try:
                _regular(fd)
                os.fchown(fd,READER_UID,READER_GID)
                os.fchmod(fd,0o600)
            finally:
                os.close(fd)
        return digest
    finally:
        os.close(directory)


def main():
    if os.getuid()!=0 or os.geteuid()!=0:
        raise ValueError("HA startup requires root only for data mount preparation")
    digest=prepare_data()
    # API access is not requested; avoid passing Supervisor tokens to the app.
    env={k:v for k,v in os.environ.items() if k not in {"SUPERVISOR_TOKEN","HASSIO_TOKEN"}
         and not k.startswith("WMR_")}
    env.update(WMR_DEPLOYMENT="haos",WMR_DATABASE="/data/"+DB_NAME,
               WMR_WINDOW_MODEL_MANIFEST_SHA256=digest)
    os.setgroups([])
    os.setgid(READER_GID)
    os.setuid(READER_UID)
    # No privilege regain through a setuid binary or exec after dropping root.
    libc=ctypes.CDLL(None,use_errno=True)
    if libc.prctl(38,1,0,0,0)!=0: # Linux PR_SET_NO_NEW_PRIVS
        raise OSError("Could not disable privilege gain")
    if os.getuid()!=READER_UID or os.geteuid()!=READER_UID or os.getgid()!=READER_GID:
        raise OSError("Could not drop privileges")
    os.execve(sys.executable,[sys.executable,"-m","uvicorn","reader.app:app","--host","0.0.0.0",
              "--port","8080","--no-proxy-headers","--no-access-log"],env)


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,TypeError,RecursionError):
        # Do not log paths, configured hashes, options, or native error text.
        sys.exit("Water Meter Reader HA startup failed: check private data and app options")
