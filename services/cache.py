"""
Small helpers against slow pages (many ERPNext requests per page call):

    ttl_cache(seconds)   remember a function result for a few seconds
                         (per argument tuple); clear_all() after a write
    pmap(fn, items)      run fn for every item in parallel threads
                         (ERPNext answers one by one, but can serve several at once)

The cache lives in the backend process only. It is cleared by the services
after every write (order, report, payment …), so the own action shows at once;
changes made directly in ERPNext show after at most the TTL.
"""

import contextvars
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from typing import Any, Callable, Iterable

_caches: list[dict] = []
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="erp")


def ttl_cache(seconds: float):
    def decorate(function: Callable):
        store: dict[tuple, tuple[float, Any]] = {}
        _caches.append(store)

        @wraps(function)
        def wrapper(*args, **kwargs):
            key = (args, tuple(sorted(kwargs.items())))
            now = time.monotonic()
            hit = store.get(key)
            if hit and now - hit[0] < seconds:
                return hit[1]
            value = function(*args, **kwargs)
            with _lock:
                store[key] = (now, value)
            return value

        wrapper.cache_clear = store.clear
        return wrapper
    return decorate


def clear_all() -> None:
    with _lock:
        for store in _caches:
            store.clear()


def pmap(function: Callable, items: Iterable) -> list:
    """[function(item) for item in items], up to 8 at a time, same order."""
    items = list(items)
    if len(items) <= 1:
        return [function(item) for item in items]
    # each task gets a copy of the context: main.py still counts its ERPNext requests
    futures = [_pool.submit(contextvars.copy_context().run, function, item) for item in items]
    return [f.result() for f in futures]
