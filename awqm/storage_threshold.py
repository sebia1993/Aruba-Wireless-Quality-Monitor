"""Exact operator scope for the Desktop collection stop floor; no Service grant."""
import os
import re
from secrets import token_hex
import stat
from pathlib import Path
from threading import RLock

from .fs_safe import atomic_write_bytes
from .service_config import safe_path

_VALUES=(3,5,7)


class StorageThreshold:
    def __init__(self,root):
        self.root=Path(root)
        self._lock=RLock()
        self._current=self._read()

    def _path(self):
        return safe_path(self.root,"config/storage-stop-percent")

    def _read(self):
        path=self._path()
        try:
            def identity(info):
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                        or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("invalid storage stop policy")
                return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns
            before=identity(path.lstat())
            fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0))
            with os.fdopen(fd,"rb") as stream:
                value=stream.read(38)
                if identity(os.fstat(stream.fileno()))!=before or identity(self._path().lstat())!=before:
                    raise ValueError("storage stop policy changed")
            match=re.fullmatch(rb"([357]) ([0-9a-f]{32})\n",value)
            if match is None:
                raise ValueError("invalid storage stop policy")
            return int(match[1]),match[2].decode("ascii")
        except FileNotFoundError:
            return 5,"0"*32

    def current(self):
        return self._current[0]

    def describe(self):
        percent,revision=self._current
        return {"percent":percent,"revision":revision}

    def configure(self,expected,percent,*,authorized):
        if (type(expected) is not str or re.fullmatch("[0-9a-f]{32}",expected) is None
                or type(percent) is not int or percent not in _VALUES
                or not callable(authorized)):
            raise ValueError("3, 5, 7% only")
        with self._lock:
            observed=self._current
            if authorized() is not True or self._read()!=observed or observed[1]!=expected:
                raise ValueError("storage stop approval changed")
            if percent!=observed[0]:
                path=self._path()
                path.parent.mkdir(parents=True,exist_ok=True)
                if authorized() is not True or self._read()!=observed:
                    raise ValueError("storage stop approval changed")
                updated=(percent,token_hex(16))
                atomic_write_bytes(self._path(),f"{updated[0]} {updated[1]}\n".encode("ascii"))
                if self._read()!=updated:
                    raise ValueError("storage stop write not verified")
                self._current=updated
            return self.describe()
