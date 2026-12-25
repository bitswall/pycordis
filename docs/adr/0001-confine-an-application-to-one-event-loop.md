# Confine an application to one event loop

Upstream relies on JavaScript running on a single thread. We need sync and async access, on both GIL and free-threaded Python. Each root context therefore belongs to one event loop and its thread, and other threads call into it through a `Portal`. The alternative, locking every context, would add cost to every service access, and holding locks while running user callbacks invites deadlocks.

## Consequences

One application does not run its components in parallel. Parallel work goes to threads or processes started by a component, or to several root contexts.
