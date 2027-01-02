"""Serialize publication, reads of derived indexes and withdrawal per replica."""
from contextlib import contextmanager, ExitStack
import threading
import weakref


_guard = threading.Lock()
_locks = weakref.WeakValueDictionary()


@contextmanager
def locked(*paths, cancel=None):
    # Multi-library traversals always acquire in the same order. ExitStack
    # keeps a strong reference until release, including on partial acquisition.
    with ExitStack() as stack:
        for path in sorted({p.resolve() for p in paths}):
            with _guard:
                lock = _locks.get(path)
                if lock is None:
                    lock = _locks[path] = threading.RLock()
            if cancel is None:
                lock.acquire()
            else:
                while not lock.acquire(timeout=.05):
                    if cancel.is_set():
                        raise InterruptedError
            stack.callback(lock.release)
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        yield
