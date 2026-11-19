"""WAAI API client package."""

try:
    from .client import LoginError, WaaiClient

    __all__ = ["LoginError", "WaaiClient"]
except ImportError:
    __all__: list[str] = []