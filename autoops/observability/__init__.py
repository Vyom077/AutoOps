"""Optional observability. Importing this package loads no third-party SDK."""

from autoops.observability.tracing import Span, Tracer, get_tracer

__all__ = ["Span", "Tracer", "get_tracer"]
