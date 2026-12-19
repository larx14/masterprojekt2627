"""services/cache.py: short cache and parallel lookups."""

import threading
import time

from services.cache import clear_all, pmap, ttl_cache


def test_ttl_cache_and_clear():
    calls = []

    @ttl_cache(60)
    def load(x):
        calls.append(x)
        return x * 2

    assert load(2) == 4 and load(2) == 4 and calls == [2]
    assert load(3) == 6 and calls == [2, 3]
    clear_all()
    load(2)
    assert calls == [2, 3, 2]


def test_ttl_cache_expires():
    calls = []

    @ttl_cache(0.05)
    def load():
        calls.append(1)
        return len(calls)

    load(); load()
    time.sleep(0.08)
    load()
    assert len(calls) == 2


def test_pmap_keeps_order_and_runs_in_parallel():
    threads = set()

    def work(x):
        threads.add(threading.get_ident())
        time.sleep(0.05)
        return x + 1

    start = time.perf_counter()
    assert pmap(work, range(8)) == list(range(1, 9))
    assert time.perf_counter() - start < 0.3          # not 8 x 0.05 s one after the other
    assert len(threads) > 1


def test_erpnext_client_counts_requests(monkeypatch):
    from Agent.tools import erpnext_client
    counter = [0]
    token = erpnext_client.REQUEST_COUNT.set(counter)
    try:
        session = erpnext_client._session()
        assert session is erpnext_client._session()     # same keep-alive session in one thread
        assert counter[0] == 2
    finally:
        erpnext_client.REQUEST_COUNT.reset(token)


def test_message_counts_route_before_process_id(monkeypatch):
    from api.process_routes import router
    paths = [r.path for r in router.routes]
    assert paths.index("/processes/message-counts") < paths.index("/processes/{process_id}")
    from services.chat_service import ChatService
    import services.chat_service as chat
    monkeypatch.setattr(chat.db, "execute", lambda sql, params=None: [("a", 3), ("b", 1)])
    assert ChatService.agent_message_counts() == {"a": 3, "b": 1}
