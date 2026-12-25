"""Tests of the synchronous access layer, which has no upstream counterpart."""

import threading

import pytest
from pycordis import Portal, Service


class Greeter(Service):
    """A service with a sync and an async method."""

    def __init__(self, ctx, config):
        """Provide the service as `ctx.greeter`."""
        super().__init__(ctx, "greeter")
        self.prefix = config

    def hello(self, name):
        """Greet synchronously, and report the running thread."""
        return f"{self.prefix} {name}", threading.get_ident()

    async def hello_async(self, name):
        """Greet asynchronously."""
        return f"{self.prefix} {name}"

    def fail(self):
        """Raise an error to the caller."""
        raise ValueError("boom")


def test_portal_lifecycle():
    """Blocking code can use components, services and disposal."""
    with Portal() as portal:
        fiber = portal.use(Greeter, "hi")
        greeter = portal.get("greeter")
        text, thread = greeter.hello("sync")
        assert text == "hi sync" and thread != threading.get_ident()
        assert greeter.hello_async("async") == "hi async"
        assert greeter.prefix == "hi"
        with pytest.raises(ValueError, match="boom"):
            greeter.fail()
        portal.call(fiber.dispose)
        assert portal.get("greeter") is None


def test_portal_from_many_threads():
    """Calls from any thread are serialized on the loop of the context."""
    with Portal() as portal:
        counter = []
        portal.call(lambda: portal.ctx.provide("counter", counter) and None)

        def add():
            """Append through the portal repeatedly."""
            for _ in range(50):
                portal.call(lambda: portal.ctx.counter.append(1))

        threads = [threading.Thread(target=add) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(counter) == 400


def test_portal_misuse():
    """A blocking call on the loop thread would deadlock, so it is rejected."""
    portal = Portal()
    with pytest.raises(RuntimeError, match="not running"):
        portal.call(lambda: None)
    disposed = []
    with portal:
        portal.use(lambda ctx: lambda: disposed.append(1))
        with pytest.raises(RuntimeError, match="deadlock"):
            portal.call(lambda: portal.call(lambda: None))
    # closing the portal reverts every component
    assert disposed == [1]
