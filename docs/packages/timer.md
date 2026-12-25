# pycordis-timer

The service `std:timer`. Timers are cancelled when the component that created
them unloads. Ported from upstream `packages/timer`.

```python
async def component(ctx):                 # inject = ["std:timer"]
    ctx.timeout(callback, 5)              # once; returns a disposer
    ctx.interval(callback, 60)            # repeatedly; returns a disposer
    await ctx.timeout(0.5)                # like asyncio.sleep(), but fails on unload
    async for _ in ctx.interval(1): ...   # at each tick
    save = ctx.debounce(callback, 1)      # after 1 second without a call
    send = ctx.throttle(callback, 1)      # at most once per second
```

- **Delays are in seconds**, as everywhere in Python; upstream uses milliseconds.
- Callbacks may be asynchronous. Their errors are reported to the component registry, and hence logged.
- An interval does not drift, and skips the ticks that it missed while the event loop was busy.
- `throttle(..., no_trailing=True)` drops early calls instead of running the last one later. `dispose()` cancels the function.
- Waiting raises `FiberError` if the component unloads.

Not ported: the deprecated `setTimeout()` and `setInterval()`, and `throw()` of the iterator.
