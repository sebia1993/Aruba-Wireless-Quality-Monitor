"""Non-secret, one-use guide to the exact previously active restore cohort.

This is deliberately not a collector start capability. A different process
must reauthenticate using the existing per-device start controls; no password,
connection session, or approval is carried over the collection pointer switch.
"""
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from threading import RLock
from time import monotonic

from .fs_safe import atomic_write_bytes
from .manual_history_plan import _stamp
from .service_config import safe_path


class RestoreResumeOffer:
    def __init__(self, root, *, binding, revision, profile_binding):
        self.root=Path(root)
        self._binding,self._revision,self._profile_binding=binding,revision,profile_binding
        self._lock=RLock()
        self._capture=None

    def _path(self):
        return safe_path(self.root,"config/restore-resume-offer.json")

    @staticmethod
    def _valid_targets(ids):
        return (type(ids) in (list,tuple) and 0<len(ids)<=128 and
                all(type(i) is str and re.fullmatch(r"WLC-[1-9][0-9]{0,5}",i) for i in ids)
                and len(set(ids))==len(ids))

    def capture(self,session,ids):
        with self._lock:
            self._capture=None
            if not session or not self._valid_targets(ids):return 0
            ids=tuple(sorted(ids));owner=self._binding();scope=self._profile_binding(ids)
            revision=self._revision()
            if not owner or not scope or type(revision) is not int or revision<0:return 0
            self._capture=(session,owner,revision,ids,scope,monotonic()+900)
            return len(ids)

    def cancel(self,session):
        with self._lock:
            if self._capture and self._capture[0]==session:self._capture=None

    def publish(self,session,new_revision):
        with self._lock:
            capture=self._capture
            if not capture or capture[0]!=session:return False
            self._capture=None
            _,owner,old_revision,ids,scope,expires=capture
            if (new_revision!=old_revision+1 or monotonic()>=expires or
                    owner!=self._binding() or scope!=self._profile_binding(ids)):return False
            path=self._path()
            _stamp(path)  # refuse reparse point, directory, or hard-linked member
            data={"version":1,"owner":owner,"revision":new_revision,"targets":list(ids),
                  "scope":scope,"receipt":token_urlsafe(24)}
            atomic_write_bytes(path,json.dumps(data,separators=(",",":"),ensure_ascii=True).encode())
            return True

    def _read(self):
        try:
            path=self._path();before=_stamp(path)
            if before is None or not 0<before[2]<=16384:return None
            with os.fdopen(os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)),"rb") as f:
                raw=f.read(16385)
            if _stamp(path)!=before or len(raw)!=before[2]:return None
            data=json.loads(raw)
            if (type(data) is not dict or set(data)!={"version","owner","revision","targets","scope","receipt"}
                    or data["version"]!=1 or type(data["revision"]) is not int
                    or data["owner"]!=self._binding() or data["revision"]!=self._revision()
                    or not self._valid_targets(data["targets"]) or not data["scope"]
                    or data["scope"]!=self._profile_binding(tuple(data["targets"]))
                    or type(data["receipt"]) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{32}",data["receipt"])):return None
            return path,before,data
        except (OSError,ValueError,TypeError,RuntimeError):return None

    def status(self):
        with self._lock:
            read=self._read()
            if read is None:return None
            data=read[2]
            return {"targets":data["targets"],"receipt":data["receipt"],"start_automatically":False}

    def consume(self,receipt,*,approved):
        with self._lock:
            read=self._read()
            if approved is not True or read is None or receipt!=read[2]["receipt"]:return None
            path,before,data=read
            if _stamp(path)!=before:return None
            path.unlink()
            return data["targets"]
