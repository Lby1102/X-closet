"""Provider errors and stable business error types for virtual try-on."""

from __future__ import annotations

from app.core.errors import ApiError, CODES


class TryonConfigurationError(ApiError):
    code = "TRYON_CONFIGURATION_MISSING"
    status_code = 500


class PersonInvalid(ApiError):
    code = "PERSON_INVALID"
    status_code = 422


class QualityFailed(ApiError):
    code = "QUALITY_FAILED"
    status_code = 422


class TryonProviderError(ApiError):
    code = CODES.UPSTREAM_FAILED
    status_code = 502
    retryable = True


__all__ = [
    "PersonInvalid",
    "QualityFailed",
    "TryonConfigurationError",
    "TryonProviderError",
]
