"""pycordis: a Python implementation of Cordis, a meta-framework of spatiotemporal composability."""

from .component import Component, ComponentRegistry, Inject, Runtime
from .context import Context
from .events import EventEmitter, EventOptions
from .fiber import (
    Disposer,
    EffectMetadata,
    Fiber,
    FiberError,
    FiberOptions,
    FiberState,
    Snapshot,
    StandardSchema,
    UpdateSupersededError,
)
from .portal import Portal
from .reflect import Accessor, Impl, ServiceRegistry
from .service import Service
from .utils import AbortSignal, Result, SuppressedError, Symbol, Tracker, ValidationError, symbols, unwrap

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = [
    "AbortSignal", "Accessor", "Component", "ComponentRegistry", "Context", "Disposer", "EffectMetadata",
    "EventEmitter", "EventOptions", "Fiber", "FiberError", "FiberOptions", "FiberState", "Impl", "Inject",
    "Portal", "Result", "Runtime", "Service", "ServiceRegistry", "Snapshot", "StandardSchema",
    "SuppressedError", "Symbol", "Tracker", "UpdateSupersededError", "ValidationError", "symbols", "unwrap",
]  # fmt: skip
