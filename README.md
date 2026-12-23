# HomeEnergyFlow

HomeEnergyFlow provides a small, read-only Python interface for historical residential energy measurements. It standardizes station metadata, parameter names, timestamps, and pandas DataFrames.

## Status and provider support

**Deye:** The adapter uses the `deyecloud` package, its instance-scoped authentication, station pagination, and station history methods. You must provide `base_url` explicitly; the package does not choose a region or endpoint. Energy fields include `pv_energy`, grid import/export, battery charge/discharge, `grid_net_energy`, `battery_net_energy`, and calculated `load_energy` at day/month/year resolutions. Net grid energy is import minus export; net battery energy is discharge minus charge; load energy is PV generation plus those two net flows. Missing inputs propagate as NaN. Native frame fields are `pv_power`, `load_power`, and `battery_soc`. Hourly aggregation and battery/grid time-resolved power are not exposed.

**Buderus:** The adapter follows the verified Open Web API behavior supplied for this project: API key in `x-api-key`, `/gateways` discovery, recording-directory discovery, and gateway-scoped energy-monitoring recordings. It supports hourly (`PT1H`), daily (`P1D`), and monthly (`P1M`) recordings for `hp_compressor_energy`, `hp_auxiliary_energy`, `hp_thermal_energy`, `hp_heating_energy`, and `hp_dhw_energy`, subject to gateway-advertised paths. It does not request the unadvertised `electricity` metric and does not currently provide `hp_electrical_energy` or heating/DHW electrical totals. The API has account-specific base URL and its station timezone defaults to `Europe/Berlin`; both can be configured. It is read-only and does not expose control operations.

**Weather:** `WeatherClient` queries the Open-Meteo Historical Weather API for daily mean 2 m temperature and daily sunshine duration at a latitude/longitude. Construct it from coordinates or use `WeatherClient.from_city("Berlin", country_code="DE")`; city resolution uses the Open-Meteo geocoder. Use `WeatherClient.search_cities(...)` to inspect matches and pass a selected `WeatherLocation` to `WeatherClient.from_location(...)` when names are ambiguous. It returns `outdoor_temperature` in °C and `sunshine_hours` in hours, with local-day timestamps. This is reanalysis-based historical data, not a local weather-station observation. The public endpoint requires no API key for non-commercial use; check the provider terms for other use cases. [Historical API](https://open-meteo.com/en/docs/historical-weather-api), [Geocoding API](https://open-meteo.com/en/docs/geocoding-api).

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

Weather history supports `day` (default), `hour`, and `native` (`hour`). Monthly and yearly requests are unsupported. Date ranges are start-inclusive/end-exclusive; day boundaries must be local midnight and hour boundaries must be full local hours. `sunshine_hours` is Open-Meteo's `sunshine_duration` divided by 3,600; hourly values refer to the preceding hour, and daily values follow the provider's WMO-style irradiance threshold definition.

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

The history interval includes `start` and excludes `end`. Naive datetimes are interpreted in station local time; aware datetimes are converted there. Calendar boundaries must align to the requested resolution. Output uses a station-local, timezone-aware `DatetimeIndex` named `timestamp`; columns use standardized parameter IDs and missing values remain NaN. Ambiguous or nonexistent local times are rejected. Deye native resolution means the API's frame data, not a resampled series.

Deye station energy totals use the API's generation, purchase, grid, charge, and discharge values. The library does not integrate sparse power samples. `deyecloud` currently documents frame/day/month/year station history; the adapter does not advertise unsupported hourly aggregation.

Client objects own their authentication state. Do not share an instance between threads unless the provider client documents thread safety. Call `close()` or use either client as a context manager to release session resources.

## Development

```bash
pytest
ruff check src tests
```

The tests are mocked unit tests. Authenticated integration tests against real installations remain necessary, including confirmation of Deye station timezone, field availability, units, retention, and API error mapping. No credentials or private measurements belong in source control.
