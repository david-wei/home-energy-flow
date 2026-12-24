# HomeEnergyFlow technical reference

This document records provider behavior, data semantics, local configuration, caching and retrieval choices, and development guidance. For a user-focused overview and quick start, see the [README](../README.md).

## Status and provider support

**Deye:** The adapter uses the `deyecloud` package, its instance-scoped authentication, station pagination, and station history methods. You must provide `base_url` explicitly; the package does not choose a region or endpoint. Energy fields include `pv_energy`, grid import/export, battery charge/discharge, `grid_net_energy`, `battery_net_energy`, and calculated `load_energy` at hourly/day/month/year resolutions. Hourly direct energy values are integrated from the provider's five-minute power samples. Missing five-minute power samples are treated as zero for hourly energy integration; missing values in daily/monthly/yearly recordings and battery state of charge remain NaN. Net grid energy is import minus export; net battery energy is discharge minus charge; load energy is PV generation plus those two net flows. Battery state of charge remains available hourly; frame power fields are used internally to calculate hourly energy and are not exposed as history parameters.

**Buderus:** The adapter follows the verified Open Web API behavior supplied for this project: API key in `x-api-key`, `/gateways` discovery, recording-directory discovery, and gateway-scoped energy-monitoring recordings. It supports hourly (`PT1H`), daily (`P1D`), and monthly (`P1M`) recordings for `hp_compressor_energy`, `hp_auxiliary_energy`, `hp_thermal_energy`, `hp_heating_energy`, and `hp_dhw_energy`, subject to gateway-advertised paths. When thermal, compressor, and auxiliary energy are all available, it also exposes `hp_efficiency` as a percentage: 100 × thermal energy / (compressor energy + auxiliary energy); zero or missing electrical input yields NaN. It does not request the unadvertised `electricity` metric and does not currently provide `hp_electrical_energy` or heating/DHW electrical totals. The API has account-specific base URL and its station timezone defaults to `Europe/Berlin`; both can be configured. It is read-only and does not expose control operations.

**Weather:** `WeatherClient` queries the Open-Meteo Historical Weather API for daily mean 2 m temperature and daily sunshine duration at a latitude/longitude. Construct it from coordinates or use `WeatherClient.from_city("Berlin", country_code="DE")`; city resolution uses the Open-Meteo geocoder. Use `WeatherClient.search_cities(...)` to inspect matches and pass a selected `WeatherLocation` to `WeatherClient.from_location(...)` when names are ambiguous. It returns `outdoor_temperature` in °C and `sunshine_hours` in hours, with local-day timestamps. The archive endpoint can reject its current, incomplete date; the client limits requests to completed local days and returns no rows for an unavailable current day. This is reanalysis-based historical data, not a local weather-station observation. The public endpoint requires no API key for non-commercial use; check the provider terms for other use cases. [Historical API](https://open-meteo.com/en/docs/historical-weather-api), [Geocoding API](https://open-meteo.com/en/docs/geocoding-api).

## Install

```bash
pip install -e ".[dev,notebook]"
```

Obtain Deye developer application credentials through the [Deye Cloud developer portal](https://developer.deyecloud.com/). Bosch API access and product availability are described at the [Bosch Home Comfort developer portal](https://developer.bosch-homecomfortgroup.com/).

## Usage

```python
import os
from home_energy_flow import DeyeClient

pv = DeyeClient(
    app_id=os.environ["DEYE_APP_ID"],
    app_secret=os.environ["DEYE_APP_SECRET"],
    email=os.environ["DEYE_EMAIL"],
    password=os.environ["DEYE_PASSWORD"],
    base_url=os.environ["DEYE_API_URL"],
    timezone="Europe/Berlin",  # only needed if station metadata omits its timezone
)

stations = pv.stations()
metadata = pv.parameters(stations[0].id)
df = pv.history(stations[0].id, "2026-01-01", "2026-02-01", "day")
```

Weather queries use coordinates and an explicit IANA timezone:

```python
from home_energy_flow import WeatherClient

weather = WeatherClient.from_city("Berlin", country_code="DE")
df_weather = weather.history("2026-01-01", "2026-02-01")
```

To inspect ambiguous matches first:

```python
options = WeatherClient.search_cities("Springfield")
[(place.id, place.name, place.admin1, place.country) for place in options]

# Select the intended option from `options` after inspecting the list.
weather = WeatherClient.from_location(options[0])
```

Weather history supports `day` (default) and `hour`. Monthly and yearly requests are unsupported. Date ranges are start-inclusive/end-exclusive; day boundaries must be local midnight and hour boundaries must be full local hours. `sunshine_hours` is Open-Meteo's `sunshine_duration` divided by 3,600; hourly values refer to the preceding hour, and daily values follow the provider's WMO-style irradiance threshold definition.

For local development, copy `.env.example` to `.env`, fill in credentials, and use the explicit helper:

```python
from home_energy_flow.dev_credentials import (
    load_dev_env,
    deye_from_env,
    buderus_from_env,
)

load_dev_env()  # process environment values take precedence by default
pv = deye_from_env()
hp = buderus_from_env()
```

The repository `.env` file is git-ignored and currently contains blank credential slots. Do not put credentials in notebooks or commit `.env`.

The history interval includes `start` and excludes `end`. Naive datetimes are interpreted in station local time; aware datetimes are converted there. Calendar boundaries must align to the requested resolution. Output uses a station-local, timezone-aware `DatetimeIndex` named `timestamp`; columns use standardized parameter IDs and missing values remain NaN except for missing Deye five-minute power samples, which contribute zero to hourly energy integration. Ambiguous or nonexistent local times are rejected. Resolution names describe package-level output; Deye hourly energy values are fetched from five-minute frame records and integrated as power × five minutes before caching.

Deye station energy totals use the API's generation, purchase, grid, charge, and discharge values. The library does not integrate sparse power samples. Deye hourly power values are means of the provider's frame samples; the package does not expose five-minute resolution as a public history resolution.

Client objects own their authentication state. Do not share an instance between threads unless the provider client documents thread safety. Call `close()` or use either client as a context manager to release session resources.

## Historical retrieval and caching

Energy clients and `WeatherClient` keep an instance-local in-memory cache of parsed history chunks. The default budget is approximately 64 MiB per client; pass `cache_size_mb=0` to disable it. `cache_info()` reports approximate memory, capacity, hits, misses, expirations and evictions, and `clear_cache()` empties that client's history cache. Call `history(..., refresh=True)` to refetch the requested chunks; failed refreshes raise an error instead of returning stale cached data. Returned frames are copies, so editing one does not alter later results. The cache uses canonical local calendar chunks (hour: day, day: month, month/year: year), age-based TTLs (5 minutes for the current chunk, 30 minutes for chunks up to two days old, 6 hours up to seven days, then 24 hours), and LRU eviction. Cache instances are not thread-safe.

The adapters split canonical chunks into bounded requests using conservative limits: Deye day histories use 30 days per request, monthly histories 12 months and yearly histories 10 years; Bosch recordings use 366 daily, 744 hourly, or 24 monthly samples per request; Open-Meteo uses 366 daily or 744 hourly samples. These limits prevent oversized responses and are configurable through each client's `history_page_sizes` mapping. Deye's wrapper does not expose a documented history pagination contract; the adapter uses the verified `startAt`/`endAt` date window fields and does not send its legacy page/size options. Bosch recording history has no verified page token contract; it is retrieved in date windows. Open-Meteo archive responses are checked against the exact requested timestamp sequence and incomplete responses are rejected before caching. Deye and Bosch retention, hard record caps, rate limits, and possible silent truncation remain account/API-version dependent and have not been independently documented; inspect debug logs and validate against the target installation before relying on long historical ranges. No missing values are filled with zero or interpolated.

Deye responses cache all fields returned by a station history call, so adding a parameter already present in the response reuses the same chunk. Bosch entries are keyed by recording resource, allowing standardized aliases to share data. Weather entries contain both supported variables for a location, resolution, and canonical time chunk. Streamlit keeps clients in session state and uses these library caches; the refresh button passes `refresh=True` to history retrieval.

## Development

```bash
pytest
ruff check src tests
```

The tests are mocked unit tests. Authenticated integration tests against real installations remain necessary, including confirmation of Deye station timezone, field availability, units, retention, and API error mapping. No credentials or private measurements belong in source control.

## Web application

The optional Streamlit application is a local historical data explorer. It discovers Deye and Bosch stations from configured clients, combines their metadata with the existing Open-Meteo weather client, and builds line plots and a table from one prepared dataset. It supports multiple named views, per-view parameter selections, calendar date selection, explicit or automatic common resolutions, and a combined weather plot with temperature and sunshine on separate y-axes. Provider failures are reported per selected series so successful sources can still be explored.

Install and start it with:

```bash
pip install -e ".[app]"
streamlit run app/app.py
```

For local development, set credentials through the existing ignored `.env` file using the keys in `.env.example`; the app loads it on startup. Deye requires `DEYE_API_URL` explicitly, and Bosch requires `BOSCH_API_URL`; the app does not guess an endpoint. Providers without credentials are skipped and do not prevent startup. Streamlit secrets can also populate process environment variables before startup when deploying.

Open **Settings** to create a view. Select discovered energy stations, enter a city name, search, then choose the matching city from the results. The selected location's coordinates and timezone are stored with the view; coordinates are not shown in settings. Save the view, then choose its stations and parameters in the sidebar. Weather is available for every view. Presets use the view timezone and include both displayed dates. Auto selects hourly through eight days, daily through seven months, weekly through twelve months, and monthly through ten years, falling back when selected parameters do not share the preferred resolution. Weekly and quarterly resolutions aggregate supported provider data. When no common resolution exists, adjust the parameter or resolution selection. Zoom and pan affect only the retrieved plot.

The application stores shared view definitions in the ignored `config/views.json`; `config/views.example.json` contains placeholders. Streamlit's local settings are under `.streamlit/`, and `secrets.toml` is git-ignored. View files contain station IDs and location metadata but no credentials. Each browser stores its most recent view, selected fields, date range, and resolution in a one-year cookie; the cookie contains no credentials. The app has no user login or access control and is intended for local use or a trusted private network. Provider clients are session-local and history caches are bounded and session-local. Native resolution varies by provider. Monthly/yearly queries require aligned calendar boundaries, and weather currently supports hourly and daily history only. Some providers return aggregate intervals with different semantics; the app preserves each provider's returned timestamps and does not interpolate.

Run application and library tests with `pytest`; run lint with `ruff check src app tests`.
