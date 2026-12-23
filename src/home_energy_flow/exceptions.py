"""Exceptions raised by HomeEnergyFlow."""


class EnergyDataError(Exception):
    """Base class for library errors."""


class AuthenticationError(EnergyDataError):
    """Authentication failed."""


class APIConnectionError(EnergyDataError):
    """The provider could not be reached."""


class APIResponseError(EnergyDataError):
    """The provider returned an invalid or unsuccessful response."""


class RateLimitError(APIResponseError):
    """The provider rejected a request because of rate limits."""


class QueryValidationError(EnergyDataError, ValueError):
    """A history query is invalid."""


class UnsupportedParameterError(QueryValidationError):
    """A parameter or resolution is unsupported."""
