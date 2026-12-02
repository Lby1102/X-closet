"""The adapter boundary between review rules and the real confirmed closet.

The public review.check signature intentionally has four arguments.  This module
is configured once by the application at startup so the checker can query only
confirmed garments for the user it receives.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from contextlib import contextmanager
from inspect import isawaitable
from typing import Any, Iterator, Protocol, TypeAlias

GarmentRecord: TypeAlias = Mapping[str, Any]
LoaderResult: TypeAlias = Sequence[GarmentRecord] | Awaitable[Sequence[GarmentRecord]]


class ConfirmedWardrobeLoader(Protocol):
    """Application adapter returning confirmed garments for one user only."""

    def __call__(self, user_id: str) -> LoaderResult: ...


_loader: ConfirmedWardrobeLoader | None = None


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
    """Temporarily install a loader without changing the four-argument API."""

    global _loader
    previous = _loader
    _loader = loader
    try:
        yield
    finally:
        _loader = previous


async def load_confirmed_wardrobe(user_id: str) -> list[GarmentRecord]:
    if _loader is None:
        raise RuntimeError(
            "No confirmed-wardrobe loader configured. "
            "Register the application's user-scoped closet adapter at startup."
        )
    result = _loader(user_id)
    if isawaitable(result):
        result = await result
    return list(result)
