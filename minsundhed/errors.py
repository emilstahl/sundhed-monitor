"""Exception types."""


class LoginRequired(Exception):
    """No valid session and refresh failed - user must log in again and capture traffic."""


class ApiError(Exception):
    """Unexpected API / network error."""


class RetryNeeded(Exception):
    """Session was refreshed mid-fetch (user context reset) -> re-switch and retry person."""


class AccessDenied(ApiError):
    """401/403 while the session is still valid: no right to this data for this person."""
