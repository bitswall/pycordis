# pycordis (core)

A Python port of the Cordis core library. It tracks upstream commit
[`8dece7f`](https://github.com/cordiverse/cordis/commit/8dece7f6eaa8ee464ac62a2982476056f635cecf)
(`4.0.0-rc.16`). Python 3.12+, no dependencies.

## Example

```python
import asyncio

from pycordis import Component, Context, Service


class Greeter(Service):
    """A class component that provides `ctx.greeter`."""

    def __init__(self, ctx, config):
        super().__init__(ctx, "greeter")
        self.prefix = config["prefix"]

    def hello(self, name):
        return f"{self.prefix}, {name}!"


def consumer(ctx):
    print(ctx.greeter.hello("world"))
    return lambda: print("consumer unloaded")


async def main():
    root = Context()
    # The consumer waits until `greeter` is available.
    root.use(Component.define(consumer, inject=["greeter"]))
    greeter = root.use(Greeter, {"prefix": "Hello"})
    await greeter
    await root.inject(["greeter"], lambda ctx: None)
    # Disposing the provider unloads its dependents first.
    await greeter.dispose()


asyncio.run(main())
```

Synchronous code uses a `Portal`, which runs the application in a background thread:

```python
from pycordis import Portal

with Portal() as portal:
    portal.use(Greeter, {"prefix": "Hello"})
    print(portal.get("greeter").hello("world"))
```

## Concepts

- **Component**: a function, a class, or an object with `apply`, called with `(ctx, config)`. It may have `name`, `inject` and `Config`.
- **Effect**: `ctx.effect(setup)` runs `setup`, which returns a disposer or yields several. Listeners, services and child components are effects too. All of them are reverted when the component unloads.
- **Service**: `ctx.provide(name, value)` or a `Service` subclass. A component reads `ctx.name` after declaring it in `inject`.
- **Fiber**: the running instance returned by `ctx.use()`. Await it, or call `restart()`, `update(config)` and `dispose()`.
- **Isolation**: `ctx.isolate(name)` gives a subtree its own instance of a service.
- **Events**: host an `EventEmitter` on a service, or use the global `ctx.on()` and `ctx.emit()`.

Errors that cannot be raised to a caller are dispatched as
`ctx[Context.components].on("error", listener)`, or logged to the `pycordis` logger if nobody listens.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| `setInject`, `emitAsync` | `set_inject`, `emit_async` (snake_case throughout) |
| `[Service.init]()`, `[Service.check]()` | `__cordis_init__()`, `__cordis_check__()` |
| `[Service.invoke]()` | `__call__()`; other operators work as well |
| `fiber.then(...)` | `await fiber` |
| `this` in event listeners | not passed; the event target only selects listeners |
| Standard Schema | an object with `validate(value) -> Result`, or a pydantic model |
| `AggregateError` | `ExceptionGroup` |
| Reading an undeclared property on the root gives `undefined` | raises `AttributeError`, to catch typos |
| Mixin accessors see a receiver merged from both objects | they see the source service only |
| `[Service.extend]()` stays linked to the original | makes a shallow copy |

An application belongs to one event loop and its thread. Calls from another
thread raise an error, and go through a `Portal` instead.

## Tests

```sh
python -m pytest tests/core
```
