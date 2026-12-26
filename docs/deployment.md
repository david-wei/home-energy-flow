# Web app deployment

HomeEnergyFlow's Streamlit app is an interactive viewer for the same provider clients and credential files used by the Python library. Start with the [README](../README.md) for a local walkthrough. The [technical reference](technical-reference.md) describes the library's history and cache behavior.

## Start the app

From a repository checkout, install the app dependencies and launch Streamlit:

```bash
python -m pip install -e ".[app]"
streamlit run app/app.py
```

The app loads assets and its version from the checkout, so keep the checkout available to the running process. Give that process a writable data directory; the checkout itself can be read-only.

## Configure a user

The first visit shows **Open settings** when no view exists. In **View settings**, choose **Manage data sources** to open the separate credential dialog. Select Deye Cloud or Bosch Home Comfort, enter its fields, use **Test connection**, then **Save source**. Saved fields load into the editor; secret fields are masked until **Show secrets** is enabled. Testing a source does not save it.

Back in **View settings**, create a named view, select the available energy stations, and choose a weather city. The city supplies the location and timezone used for the view. A view can include weather without an energy station. The sidebar then lets the user choose a view, fields, date range, and display resolution. **Auto** chooses a resolution based on the range and the selected fields. The sidebar title shows `Data sources (<user name>)`.

Views and credentials are saved on the server for each user. The active view, selected fields, date range, and resolution are stored as non-secret browser preferences, scoped to that user. A user can reopen **View settings** from the sidebar after creating a view.

## Authentication modes

| Mode | Setting | Identity and intended use |
| --- | --- | --- |
| Local | `HEF_AUTH_MODE=local` (default) | One local user named `local`; the app itself does not authenticate visitors. Use for a personal installation. |
| Proxy | `HEF_AUTH_MODE=proxy` | A trusted reverse proxy authenticates each visitor and supplies exactly one user identity header. Use for a shared installation. |

For proxy mode, configure the proxy to authenticate **both the page requests and Streamlit's WebSocket connection**, remove any user-supplied identity header, and inject the authenticated name in the header configured by `HEF_USER_HEADER`. Restrict direct access to the Streamlit backend. The default header name is `Remote-User`. Missing, duplicate, or invalid identities are rejected; there is no fallback to the local user. The header value is shown in the sidebar and mapped to a `proxy-<SHA-256>` directory name on disk.

The app checks the header when a Streamlit session runs. An already established session can continue until it is disconnected even if proxy authentication later expires, so set proxy session and WebSocket policies accordingly. Anyone allowed to edit provider URLs can cause the server to make HTTP(S) requests to those URLs; grant app access only to trusted users and restrict outbound network access as appropriate.

## Environment settings

Set these in the Streamlit process environment before startup:

| Variable | Default | Purpose |
| --- | --- | --- |
| `HEF_AUTH_MODE` | `local` | `local` or `proxy`. |
| `HEF_USER_HEADER` | `Remote-User` | Identity header name in proxy mode; letters, digits, and hyphens only. |
| `HEF_DATA_DIR` | Platform user data directory | Root for saved users, views, and credentials. Use an absolute, persistent path in a deployment. |
| `HEF_CACHE_SIZE_MB` | `64` | Per-client historical cache budget in MiB; `0` disables caching, maximum `4096`. |

`HEF_DATA_DIR` selects a directory; it does not supply cloud secrets. Deye and Bosch credentials are configured through the app or the library's [credential manager](../examples/manage_credentials.py). Environment variables, `.env`, and Streamlit secrets are not read as provider credentials.

## Files and permissions

Without `HEF_DATA_DIR`, the root is the platform's user data directory for `home-energy-flow`:

| Platform | Approximate root |
| --- | --- |
| Linux | `~/.local/share/home-energy-flow` |
| Windows | `%LOCALAPPDATA%\home-energy-flow` |
| macOS | `~/Library/Application Support/home-energy-flow` |

Within that root, the app writes:

```text
users/
  local/
    credentials.json
    views.json
  proxy-<SHA-256 of identity>/
    credentials.json
    views.json
```

Only directories for users who have saved data need to exist. The credential JSON contains plaintext secrets. Back up the data directory securely. The writer uses atomic, revision-checked saves and owner-only permissions on Unix where supported. On Windows, set a restrictive ACL on the data directory. Give the app process read and write access to this directory.

`python examples/manage_credentials.py` edits the local user's credential file by default. For a different file, pass `--file PATH`; the manager shows the chosen and default paths. Proxy users normally manage their own credentials in the app.

## Sessions and concurrent edits

Each Streamlit session owns its provider clients and history caches. Multiple sessions of the same user share files, not live clients. The app reloads a changed file during a relevant rerun and resets affected clients. If another session changes a file while a dialog is open, a conflicting save is rejected; review the new values and retry. Each provider connection and history request depends on its upstream API, so station discovery can fail independently for Deye, Bosch, or weather.

## Move from an older local installation

The earlier app stored shared views in `config/views.json` and loaded credentials from `.env` or process secrets. To move one local installation:

1. Stop the old app and locate the new data root shown above, or set `HEF_DATA_DIR` to the desired persistent directory.
2. Copy the old `config/views.json` to `<data-root>/users/local/views.json` if you want to keep those views.
3. Enter the old provider values in **Manage data sources** or run `python examples/manage_credentials.py` for the local user.
4. Start the new app and test each provider, then review the views and their station selections.

The app does not import old `.env` values automatically. For proxy mode, each authenticated user has a separate directory; assign or recreate views and credentials for the intended user rather than putting legacy shared data into an arbitrary proxy account.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Access error in proxy mode | Confirm the proxy sends exactly one configured identity header for page and WebSocket requests, and blocks direct backend access. |
| No energy stations | Open **Manage data sources**, test the source, and check its API URL and account access. |
| Hourly history is empty for older dates | Try daily resolution for the same range; provider retention can differ by resolution. |
| Save reports changed data | Another session saved the file first. Reopen settings, review the current fields, and retry. |
| App cannot write settings | Check `HEF_DATA_DIR` and the app process's permissions on the data root. |
