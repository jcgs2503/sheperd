from shepherd.toolkit.idempotency import IdempotencyCache


def test_cache_hit():
    cache = IdempotencyCache()
    cache.set("t1", "gmail", "search", {"q": "test"}, {"result": "ok"})
    assert cache.get("t1", "gmail", "search", {"q": "test"}) == {"result": "ok"}


def test_cache_miss():
    cache = IdempotencyCache()
    assert cache.get("t1", "gmail", "search", {"q": "test"}) is None


def test_cross_trigger_isolation():
    cache = IdempotencyCache()
    cache.set("t1", "gmail", "search", {"q": "test"}, {"result": "from-t1"})
    # Different trigger should not see t1's cache
    assert cache.get("t2", "gmail", "search", {"q": "test"}) is None


def test_clear_trigger():
    cache = IdempotencyCache()
    cache.set("t1", "gmail", "search", {"q": "a"}, {"r": 1})
    cache.set("t1", "gmail", "send", {"to": "b"}, {"r": 2})
    cache.set("t2", "gmail", "search", {"q": "a"}, {"r": 3})
    cache.clear_trigger("t1")
    assert cache.get("t1", "gmail", "search", {"q": "a"}) is None
    assert cache.get("t1", "gmail", "send", {"to": "b"}) is None
    # t2 unaffected
    assert cache.get("t2", "gmail", "search", {"q": "a"}) == {"r": 3}


def test_different_args_different_cache():
    cache = IdempotencyCache()
    cache.set("t1", "gmail", "search", {"q": "a"}, {"result": "a"})
    assert cache.get("t1", "gmail", "search", {"q": "b"}) is None
