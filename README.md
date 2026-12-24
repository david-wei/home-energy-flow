# HomeEnergyFlow

HomeEnergyFlow gives you one Python interface for historical energy and weather data from Deye, Bosch Home Comfort, and Open-Meteo. Use the library in your own analysis, or launch the included Streamlit dashboard to explore stations, fields, and date ranges.

## Requirements

- Python 3.11 or newer
- API credentials and an explicit account endpoint for Deye or Bosch data
- No API key for supported Open-Meteo historical weather queries

## Install

Clone the repository and install the library:

```bash
git clone https://github.com/david-wei/home-energy-flow.git
cd home-energy-flow
python -m pip install .
```

To use the optional dashboard, install its dependencies too:

```bash
python -m pip install ".[app]"
```

## Get historical weather

Weather queries do not require provider credentials:

```python
from home_energy_flow import WeatherClient

weather = WeatherClient.from_city("Berlin", country_code="DE")
history = weather.history("2026-01-01", "2026-02-01", resolution="day")
print(history.head())
```

If a city name matches multiple locations, inspect the choices and select the intended one:

```python
options = WeatherClient.search_cities("Springfield")
for place in options:
    print(place.id, place.name, place.admin1, place.country)

weather = WeatherClient.from_location(options[0])
```

## Query an energy station

Get provider access and credentials from the [Deye Cloud developer portal](https://developer.deyecloud.com/) or [Bosch Home Comfort developer portal](https://developer.bosch-homecomfortgroup.com/). Copy `.env.example` to `.env`, fill in your credentials and the account-specific API URL, then use the local development helpers:

```python
from home_energy_flow.dev_credentials import deye_from_env, load_dev_env

load_dev_env()
client = deye_from_env()
stations = client.stations()
history = client.history(
    stations[0].id,
    start="2026-01-01",
    end="2026-02-01",
    resolution="day",
)
print(history.head())
```

Use `buderus_from_env()` for Bosch. The `.env` file is ignored by Git; keep credentials out of notebooks and source control. The `end` date is exclusive, so the example includes January 1 through January 31.

## Launch the dashboard

After installing the app extra and setting up `.env`, run:

```bash
streamlit run app/app.py
```

Open **Settings** to create a view, select energy stations, and search for a weather city. Then select fields in the sidebar and choose the date range and resolution. Your browser remembers the latest view and selections.

## Documentation

See [the technical reference](docs/technical-reference.md) for provider fields and limitations, time and resolution rules, caching and retrieval behavior, local configuration, and development guidance.
