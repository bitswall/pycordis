# Replace JavaScript proxies with typed views

A service method must know who calls it, so that its effects are reverted with the caller. Upstream wraps services in `Proxy` objects. We create a view on each access, whose type is generated per service class so that operators, `isinstance`, `super()` and coroutine detection keep working. Passing the caller explicitly would be faster, but every service would need a different signature from upstream.

## Consequences

Reading a service from a context costs microseconds. A view keeps the methods that were called through it, so code in a hot loop should keep the service in a variable, or the bound method if every fraction of a microsecond counts. A component keeps the views of the services that it declares until it unloads, so a replaced service is not kept alive. Other contexts, such as the root and those of service methods, get a new view each time.
