# HomeEnergyFlow

HomeEnergyFlow reads historical energy and weather data through one Python interface. It supports Deye Cloud, Bosch Home Comfort, and Open-Meteo. Use the library in a script or notebook, or explore the data in the included Streamlit web app.

## Install

Python 3.11 or newer is required. From a clone of this repository:

```bash
python -m pip install -e .
```

Install optional tools as needed:

```bash
python -m pip install -e ".[app]"       # Streamlit web app
python -m pip install -e ".[notebook]"  # JupyterLab example
python -m pip install -e ".[dev]"       # tests and linting
```

## Configure energy providers

Deye needs an app ID, app secret, account email, password, and account-specific API URL. Bosch needs an API key and account-specific API URL. Configure only the providers you use. Open-Meteo weather needs no credential file.

The library and web app use the same credential format. From the repository root, run the terminal manager to see the file location and add, edit, test, or remove a provider:

```bash
python examples/manage_credentials.py
```

The manager masks saved fields until you choose to show them. Values entered during editing are visible as you type. `--status` shows the file location and configured providers without opening the editor; `--file PATH` selects another credential file. Keep the file and its backups private.

## Query historical data in Python

`CredentialStore()` reads the local user's saved configuration. This example queries the last seven completed days in the station's timezone:

```python
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from home_energy_flow import CredentialStore

credentials, _ = CredentialStore().load()
client = credentials.client("buderus")  # or "deye"
if client is None:
    raise RuntimeError("Configure this provider first")

with client:
    station = client.stations()[0]
    end = datetime.now(ZoneInfo(station.timezone)).date()
    start = end - timedelta(days=7)
    history = client.history(
        station.id, start.isoformat(), end.isoformat(), resolution="day"
    )
    print(history.head())
```

The history interval includes `start` and excludes `end`. Older hourly recordings may be unavailable even when daily recordings remain available.

Weather can be queried independently:

```python
from home_energy_flow import WeatherClient

matches = WeatherClient.search_cities("Berlin", country_code="DE")
with WeatherClient.from_location(matches[0]) as weather:
    history = weather.history("2026-01-01", "2026-02-01", resolution="day")
    print(history.head())
```

The [getting started notebook](examples/getting_started.ipynb) combines both energy providers and weather. It uses recent completed days for its hourly example.

## Run the web app

After installing the `app` extra:

```bash
streamlit run app/app.py
```

When no view exists, click **Open settings**. Use **Manage data sources** in View settings to edit credentials in a separate dialog. Then create a view, select stations and a weather city, and choose fields in the sidebar. The sidebar shows the current user name. Views and credentials persist per user; date range, active view, and selected fields remain browser preferences.

The default `local` mode has no authentication and is intended for use on your own computer. A shared installation uses `HEF_AUTH_MODE=proxy` behind an authenticating reverse proxy. See the [deployment guide](docs/deployment.md) before exposing the app to other users.

## Documentation

- [Technical reference](docs/technical-reference.md): provider fields, time and resolution rules, caching, credentials, and library API.
- [Deployment guide](docs/deployment.md): authentication, storage, settings, migration, and operational limits.
