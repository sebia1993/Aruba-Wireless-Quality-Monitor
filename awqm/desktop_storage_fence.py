"""Fence Desktop HTTP observation/metadata work during collection relocation."""
from contextlib import contextmanager
from threading import Condition,get_ident
from time import monotonic


class StorageTransitionBusy(RuntimeError):
    pass


class DesktopStorageFence:
    def __init__(self):
        self._condition=Condition()
        self._active={}
        self._exclusive=None
        self.restart_required=False

    @contextmanager
    def request(self):
        thread=get_ident()
        with self._condition:
            if self._exclusive not in (None,thread):
                raise StorageTransitionBusy()
            self._active[thread]=self._active.get(thread,0)+1
        try:
            yield
        finally:
            with self._condition:
                remaining=self._active[thread]-1
                if remaining:self._active[thread]=remaining
                else:del self._active[thread]
                self._condition.notify_all()

    @contextmanager
    def exclusive(self):
        from .desktop_exit import protected_storage
        thread=get_ident()
        with self._condition:
            if self._exclusive is not None:
                raise StorageTransitionBusy()
            self._exclusive=thread
            deadline=monotonic()+2
        try:
            with self._condition:
                while any(owner!=thread for owner in self._active):
                    remaining=deadline-monotonic()
                    if remaining<=0:
                        raise StorageTransitionBusy()
                    self._condition.wait(remaining)
            with protected_storage():
                yield
        finally:
            with self._condition:
                self._exclusive=None
                self._condition.notify_all()
