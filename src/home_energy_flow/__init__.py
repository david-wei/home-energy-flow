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
from .config_file import ConfigurationConflict
from .credentials import (
    BuderusCredentials,
    CredentialStore,
    Credentials,
    DeyeCredentials,
    ProviderSpec,
    default_credentials_path,
    provider_specs,
    validate_credentials,
)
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
    "BuderusClient", "BuderusCredentials", "ConfigurationConflict", "CredentialStore",
    "Credentials", "DateTimeLike",
    "DeyeClient", "DeyeCredentials", "EnergyClient", "EnergyDataError", "Parameter",
    "ProviderSpec",
    "QueryValidationError", "RateLimitError", "Resolution", "Station", "StationType",
    "UnsupportedParameterError", "WeatherClient", "WeatherLocation",
    "default_credentials_path", "provider_specs", "validate_credentials",
]
