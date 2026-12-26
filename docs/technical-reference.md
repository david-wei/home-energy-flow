# HomeEnergyFlow technical reference

This page describes the Python library and its data semantics. See the [README](../README.md) for a quick start and the [deployment guide](deployment.md) for the Streamlit app.

## Common client interface

`DeyeClient`, `BuderusClient`, and `WeatherClient` expose `stations()`, `parameters(station_id)`, and `history(...)`. A station has an ID, provider, name, and IANA timezone. A parameter has an ID, unit, aggregation rule, and supported resolutions. Use discovery results instead of assuming that an account exposes every station or Bosch recording.

Energy clients accept:

```text
history(station_id, start, end, resolution="day", parameters=None, *, refresh=False)
```

`parameters=None` requests all available fields at the chosen resolution. To request specific fields, pass a list of parameter IDs. Weather has one configured location, so its history call omits `station_id` and `parameters`. All clients return a pandas `DataFrame` indexed by timezone-aware local timestamps; columns use parameter IDs. An empty frame can mean the provider has no records for that interval. Some providers retain hourly data for less time than daily data.

The interval is **`[start, end)`**: `start` is included, `end` is excluded. Naive dates and times are interpreted in the station's timezone; aware timestamps are converted to it. Hour requests must use full local hours; day requests must start and end at local midnight. Month requests must use first-of-month boundaries, and year requests must use January 1 boundaries. Ambiguous or nonexistent local times are rejected. The output index is named `timestamp`; missing readings remain `NaN` unless a provider-specific rule below says otherwise.

Clients own their HTTP sessions and authentication state. Close them explicitly or use them as context managers. They are not designed for sharing across threads.

## Provider support

| Provider | Client | Native history resolutions | Main fields |
| --- | --- | --- | --- |
| Deye Cloud | `DeyeClient` | Hour, day, month, year | PV, grid, battery, derived load, hourly battery state of charge |
| Bosch Home Comfort | `BuderusClient` | Hour, day, month | Heat pump electrical and thermal energy; derived efficiency when inputs exist |
| Open-Meteo archive | `WeatherClient` | Hour, day | Outdoor temperature and sunshine duration |

Deye and Bosch API endpoints are account-specific and must be configured explicitly. The library does not choose a Deye region or Bosch API host. The credential schema accepts HTTP(S) URLs without embedded username or password. The provider client constructors also accept explicit credential arguments for direct programmatic use.

### Deye Cloud

Deye uses the `deyecloud` package for instance-scoped authentication, station discovery, and history requests. Its energy fields include `pv_energy`, grid import and export, battery charge and discharge, `grid_net_energy`, `battery_net_energy`, and `load_energy`. The net and load fields are calculated as:

```text
grid_net_energy    = grid_import_energy - grid_export_energy
battery_net_energy = battery_discharge_energy - battery_charge_energy
load_energy        = pv_energy + grid_net_energy + battery_net_energy
```

Energy values use kWh. At hourly resolution, the adapter integrates the provider's five-minute power frames. Missing five-minute power samples contribute zero to that hourly integration. Missing daily, monthly, and yearly values remain `NaN`. `battery_soc` is an hourly percentage. Five-minute power fields are internal inputs and are not public history parameters.

If station metadata does not include a timezone, configure one for Deye; otherwise station discovery cannot provide reliable local timestamps.

### Bosch Home Comfort

`BuderusClient` reads the Open Web API through `x-api-key` and discovers gateways and their advertised energy-monitoring recordings. Depending on the gateway, it can expose `hp_compressor_energy`, `hp_auxiliary_energy`, `hp_thermal_energy`, `hp_heating_energy`, and `hp_dhw_energy`, all in kWh. It does not expose control operations.

When thermal, compressor, and auxiliary recordings all exist, `hp_efficiency` is available as a percentage:

```text
100 × hp_thermal_energy / (hp_compressor_energy + hp_auxiliary_energy)
```

Zero or missing electrical input yields `NaN`. The client does not infer unavailable recordings or invent an `hp_electrical_energy` total. The configured timezone defaults to `Europe/Berlin` when the gateway does not supply one.

The Bosch API may return no hourly rows for an older interval even when daily rows exist. If an hourly query is empty, try daily resolution for the same dates before treating it as a connection failure.

### Open-Meteo weather

`WeatherClient` reads historical reanalysis for one latitude and longitude. `outdoor_temperature` is 2 m temperature in °C, and `sunshine_hours` is sunshine duration in hours. Daily temperatures are means; sunshine duration is converted from seconds. Only completed local days are requested from the archive.

Create a client directly from coordinates or resolve a city:

```python
from home_energy_flow import WeatherClient

matches = WeatherClient.search_cities("Berlin", country_code="DE")
with WeatherClient.from_location(matches[0]) as weather:
    frame = weather.history("2026-01-01", "2026-02-01", resolution="day")
```

`from_city(...)` is a shortcut when exactly one city matches. For ambiguous names, inspect `search_cities(...)` results and select a `WeatherLocation` explicitly. Weather supports hour and day history, not month or year.

## Credential files and client construction

The library owns the credential models, validation, file persistence, and provider client factory. The web app and standalone code use the same schema. The local default is `CredentialStore().path`, approximately:

| Platform | Local credential file |
| --- | --- |
| Linux | `~/.local/share/home-energy-flow/users/local/credentials.json` |
| Windows | `%LOCALAPPDATA%\home-energy-flow\users\local\credentials.json` |
| macOS | `~/Library/Application Support/home-energy-flow/users/local/credentials.json` |

Set `HEF_DATA_DIR` to change the root, or pass a path to `CredentialStore(path)`. The default then becomes `<HEF_DATA_DIR>/users/local/credentials.json`. `HEF_DATA_DIR` changes the file location; cloud credentials are never read from environment variables, `.env`, or Streamlit secrets.

From the repository root, run `python examples/manage_credentials.py` to see the file path and interactively configure providers. The script supports `--status` and `--file PATH`. It masks saved fields until you choose to reveal them; typed edits are visible in the terminal. The [getting started notebook](../examples/getting_started.ipynb) reads the same local file.

In Python:

```python
from home_energy_flow import CredentialStore

store = CredentialStore()
credentials, revision = store.load()
client = credentials.client("deye")
if client is None:
    raise RuntimeError("Configure Deye first")
with client:
    stations = client.stations()
```

An unconfigured provider returns `None`. `Credentials` contains optional `DeyeCredentials` and `BuderusCredentials` values. `provider_specs()` exposes the field labels, defaults, and secret flags used by the terminal and web editors. The JSON file has `schema_version: 1`; future versions can be validated explicitly.

`CredentialStore.load()` returns both the typed configuration and its file revision. `save(updated, revision)` validates the configuration, writes atomically, and raises `ConfigurationConflict` if another session wrote the file first. The credential file is plaintext JSON. Its directory and file have owner-only permissions on Unix where supported; on Windows, set a suitable ACL on the data directory. Protect backups as well.

## Historical retrieval and caching

Each client keeps its own parsed-history cache, with a default budget of about 64 MiB. Set `cache_size_mb=0` when constructing a client to disable it. `cache_info()` reports capacity, approximate memory, hits, misses, expirations, and evictions. `clear_cache()` empties it. `history(..., refresh=True)` refetches the requested chunks rather than returning stale data. Returned frames are copies.

Cache keys include station or location, resolution, resource, and local calendar chunk. Hourly chunks are days; daily chunks are months; month and year chunks are years. The current chunk expires after five minutes, recent completed chunks after 30 minutes or six hours, and older chunks after 24 hours. LRU eviction keeps usage within the per-client budget. Cache instances are not thread-safe.

The adapters split large chunks into bounded API requests. Deye uses up to 30 days per daily page, 12 months per monthly page, and 10 years per yearly page; Bosch uses up to 744 hourly, 366 daily, or 24 monthly samples; Open-Meteo uses up to 744 hourly or 366 daily samples. These are adapter page sizes, not promises about provider retention. Deye cache entries can serve multiple parameters from one response; Bosch entries are keyed by recording resource; weather entries contain both supported variables.

## Errors and validation

Provider failures use subclasses of `EnergyDataError`, including `AuthenticationError`, `APIConnectionError`, `APIResponseError`, and `RateLimitError`. Invalid queries raise `QueryValidationError` or `UnsupportedParameterError`. API response errors avoid embedding credentials in exception messages. Availability and retention depend on the provider account and API version; validate important historical ranges against the target installation.

The web app adds week and quarter display resolutions and aggregates provider data where supported. Its Auto mode prefers hour for up to eight days, day for up to seven months, week for up to twelve months, month for up to ten years, and year beyond that, then falls back to a common supported resolution. Library clients accept only their native history resolutions listed above.

## Development and verification

Install the development dependencies, then run:

```bash
python -m pip install -e ".[dev,app]"
python -m pytest -q
ruff check src app tests examples
```

Automated tests use fakes for provider responses and cover the library, storage, and Streamlit UI. They do not contact cloud APIs. Use the credential manager's connection test or a small read-only history query for live validation with your own account. Do not commit credentials or private measurements.
