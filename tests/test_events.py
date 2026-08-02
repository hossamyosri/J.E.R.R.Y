"""Tests for core.events.EventBus."""

import threading
from core.events import EventBus


def test_emit_and_drain():
    bus = EventBus()
    bus.emit("test", {"key": "value"})
    assert bus.pending == 1

    result = []
    drain_count = bus.drain(lambda t, d: result.append((t, d)))
    assert drain_count == 1
    assert result == [("test", {"key": "value"})]
    assert bus.pending == 0


def test_drain_with_subscriber():
    bus = EventBus()
    received = []

    def cb(data):
        received.append(data)

    bus.subscribe("topic", cb)
    bus.emit("topic", 42)
    bus.drain()

    assert received == [42]


def test_drain_subscriber_error_isolation():
    bus = EventBus()
    errors = []

    def failing(_):
        raise ValueError("oops")

    def ok(data):
        errors.append(data)

    bus.subscribe("topic", failing)
    bus.subscribe("topic", ok)
    bus.emit("topic", "hello")
    bus.drain()

    assert errors == ["hello"]


def test_subscribers_only_receive_their_topic():
    bus = EventBus()
    got_a, got_b = [], []

    bus.subscribe("a", lambda d: got_a.append(d))
    bus.subscribe("b", lambda d: got_b.append(d))

    bus.emit("a", 1)
    bus.emit("b", 2)
    bus.emit("a", 3)
    bus.drain()

    assert got_a == [1, 3]
    assert got_b == [2]


def test_pending_property():
    bus = EventBus()
    assert bus.pending == 0
    bus.emit("x")
    assert bus.pending == 1
    bus.emit("y")
    assert bus.pending == 2
    bus.drain()
    assert bus.pending == 0


def test_thread_safety():
    bus = EventBus()
    n = 1000
    barrier = threading.Barrier(n)

    def emitter():
        barrier.wait()
        for _ in range(10):
            bus.emit("t", 1)

    threads = [threading.Thread(target=emitter) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert bus.pending == n * 10
    drained = bus.drain()
    assert drained == n * 10
