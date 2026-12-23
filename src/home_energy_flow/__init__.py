"""Unified read-only access to residential energy history."""

from .base import (
    Aggregation,
    DateTimeLike,
    EnergyClient,
    Parameter,
    Resolution,
    Station,
    StationType,
)
from .buderus import BuderusClient
from .deye import DeyeClient
from .exceptions import (
    APIConnectionError,
    APIResponseError,
    AuthenticationError,
    EnergyDataError,
    QueryValidationError,
    RateLimitError,
    UnsupportedParameterError,
)
from .weather import WeatherClient, WeatherLocation

__all__ = [
    "APIConnectionError", "APIResponseError", "Aggregation", "AuthenticationError",
    "BuderusClient", "DateTimeLike", "DeyeClient", "EnergyClient", "EnergyDataError",
    "Parameter", "QueryValidationError", "RateLimitError", "Resolution", "Station",
    "StationType", "UnsupportedParameterError",
    "WeatherClient",
    "WeatherLocation",
]
