"""The adapter boundary between review rules and the real confirmed closet.

The public review.check signature intentionally has four arguments.  This module
can have a startup default or a context-local binding. Temporary bindings must
not replace another concurrent call's confirmed, user-scoped wardrobe.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from inspect import isawaitable
from typing import Any, Iterator, Protocol, TypeAlias

GarmentRecord: TypeAlias = Mapping[str, Any]
LoaderResult: TypeAlias = Sequence[GarmentRecord] | Awaitable[Sequence[GarmentRecord]]


class ConfirmedWardrobeLoader(Protocol):
    """Application adapter returning confirmed garments for one user only."""

    def __call__(self, user_id: str) -> LoaderResult: ...


_loader: ConfirmedWardrobeLoader | None = None
_scoped_loader: ContextVar[ConfirmedWardrobeLoader | None] = ContextVar(
    "review_confirmed_wardrobe_loader", default=None
)


def configure_confirmed_wardrobe_loader(loader: ConfirmedWardrobeLoader) -> None:
    """Register the database/service adapter used by :func:`review.check`.

    The loader must already enforce the project's meaning of "confirmed".  It
    receives the user ID from ``review.check`` and must never return another
    user's garments.
    """

    global _loader
    _loader = loader


def clear_confirmed_wardrobe_loader() -> None:
    """Remove the configured adapter (mainly useful for isolated tests)."""

    global _loader
    _loader = None


@contextmanager
def using_confirmed_wardrobe_loader(loader: ConfirmedWardrobeLoader) -> Iterator[None]:
    """Bind this call's context without changing the four-argument API."""

    token = _scoped_loader.set(loader)
    try:
        yield
    finally:
        _scoped_loader.reset(token)


async def load_confirmed_wardrobe(user_id: str) -> list[GarmentRecord]:
    loader = _scoped_loader.get()
    if loader is None:
        loader = _loader
    if loader is None:
        raise RuntimeError(
            "No confirmed-wardrobe loader configured. "
            "Register the application's user-scoped closet adapter at startup."
        )
    result = loader(user_id)
    if isawaitable(result):
        result = await result
    return list(result)
