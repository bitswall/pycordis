# pycordis-spec

Realizes one declaration: it imports a component by name, evaluates its
expressions, and keeps the running instance in line with later changes. Ported
from upstream `packages/spec`. Use it through
[`pycordis-include`](include.md), which documents the format.

A container of declarations subclasses `SpecHost` and assigns it to
`ctx[Spec.host_key]`. `await spec` waits until a declaration settles.
