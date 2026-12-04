"""Provider selection: settings only, never a request parameter, and never a fallback to another provider."""

from __future__ import annotations

from django.conf import settings

from .base import Info, Provider, ProviderError, ToolCall, Turn, Usage

__all__ = ["Info", "Provider", "ProviderError", "ToolCall", "Turn", "Usage", "configured"]

_override: Provider | None = None  # tests install a scripted provider here (see tests/assistant_helpers.py)


def configured() -> Provider | None:
    """The configured provider, or None when the assistant is switched off."""
    if not settings.AI_ENABLED or settings.AI_PROVIDER == "disabled":
        return None
    if _override is not None:
        return _override
    if settings.AI_PROVIDER == "local":
        from .local import LocalProvider

        return LocalProvider()
    if settings.AI_PROVIDER == "fake":
        from .fake import DemoProvider

        return DemoProvider()
    return None


def install_for_tests(provider: Provider | None) -> None:
    global _override
    _override = provider
