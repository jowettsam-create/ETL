# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project overview

**GoodSAM → REDCap ETL pipeline** for NSW Ambulance.

Fetches alert and responder data from the GoodSAM API (or reads exported CSVs), reshapes it into a
REDCap import with a repeating instrument, and optionally uploads it to REDCap. Each alert becomes one
REDCap record: one **base row** plus one **repeating row** per responder.

**Data sensitivity: PHI.** Output contains responder names, phone numbers, emails and clinical data.
Never commit output CSVs, `_debug/` JSON dumps, logs, credentials or tokens (`.gitignore` blocks the
usual ones). Don't paste real data into issues, commits or chats.

Current work and open problems are tracked in `TODO.md` — read it first.

## Files

| File | What it is |
|---|---|
| `GS2RCAPI.py` | Core engine (~3,250 lines): fetch, transform, write CSV, upload. Also importable — the GUIs call `main()` directly when frozen. |
| `GS2RCAPI_GUI.py` | "ADV" GUI (Tkinter): API or CSV input, date pickers, manual Build / Upload, welfare list, master list copy. |
| `run_daily.py` | **Headless daily run** for a scheduler (cron / Task Scheduler / container job): same steps as the LITE button; creds from env vars; lock file; dated welfare copy; deletes output CSVs older than 14 days; exit codes 0 ok / 1 config / 2 REDCap or build / 3 upload / 4 already running. |
| `app.py` | **Streamlit web app** — stopgap replacement for both GUIs on PCs that can no longer run the `.exe`. Runs `GS2RCAPI.py` as a subprocess, credentials via env vars. |
| `HOSTING.md` | **For IT:** what's needed to host the web app (network, secrets, Docker, access). |
| `Dockerfile`, `.dockerignore` | Container build for the web app (tested: non-root, health check, no data/secrets in image). |
| `deploy/oracle/` | Free hosting on Oracle Cloud (Sydney): `setup.sh` (one-command server install), `update.sh`, `compose.yaml` (app + Caddy HTTPS), `Caddyfile`, `README.md` (click-by-click). Tested locally: app only reachable through Caddy; WebSocket works. |
| `start_shared.bat` | Double-click on Windows to start the app **and** share it via ngrok (address built in; override in `%USERPROFILE%\.streamlit\ngrok_domain.txt`). Sets `GOODSAM_SHARED=1`: the app refuses to open without `APP_PASSWORD`. |
| `start_app.bat` | Double-click on Windows to start the app (localhost only; share via a tunnel such as ngrok). |
| `.streamlit/` | `config.toml` (app settings) and `secrets.toml.example`. Real `secrets.toml` is git-ignored. |
| `GS2RCAPI_GUI_Lite.py` | "LITE" GUI: one button. Asks REDCap for the last record, fetches everything since, builds, uploads. Production daily run. |
| `build_release.py` | Builds both `.exe`s with PyInstaller and packages a release folder + zip. |
| `GS2RC-ADV.spec`, `GS2RC-LITE.spec` | **Generated** by PyInstaller during `build_release.py` (contain the building PC's absolute path). Not used as build input. |
| `requirements.txt` | Python dependencies. |
| `TODO.md` | Current to-do list. |
| `IMPROVEMENT_SUGGESTIONS.md` | Longer-term ideas, with status. |

## Pipeline

```
FETCH → FILTER → DEDUPLICATE ALERTS → DEDUPLICATE RESPONDERS → BUILD REDCAP ROWS → WRITE CSV → (UPLOAD)
```

1. **Fetch** — `load_goodsam_data()` (async, `aiohttp`) gets alerts, responders and the responder
   directory. Or `--alerts` / `--responders` CSVs.
2. **Filter** — keep only 5-digit references (NSW; drops interstate). Drop test rows
   (`ANSW test`, `stagetest`, `stage test`) via `drop_and_report()`. Responders that don't match an
   alert by Integer ID are dropped. Alerts **without** responders are kept.
3. **Deduplicate alerts** (same day + reference) → one row, `duplicate_2=1`, `times_realerted=n`, extra
   values in suffixed columns (`integerid_2`, `regtime_3`, …). See `ALERT_DUPLICATE_FIELDS`.
4. **Deduplicate responders** (same person, same job) → one row, `how_many_alerts=n`,
   `accept_yesno=1` if any alert was "Accepted" or "Accepted But Dropped Later", timeline in suffixed
   columns (`assign_2`, `gsresp_3`, …). Clinical fields come from the "best" instance (scored mainly on
   `adinfo` length). See `RESPONDER_DUPLICATE_FIELDS`.
5. **Build rows** — `record_id` assigned sequentially from `--start-id` after filtering.
6. **Write** CSV, master responder list, welfare follow-up; optional upload via `post_to_redcap()`.

### Rules that must not be broken

- **Integer ID is the only link between alerts and responders** — not String ID, not Reference.
- **Base rows:** `redcap_repeat_instrument` and `redcap_repeat_instance` both blank.
  **Responder rows:** `redcap_repeat_instrument = "responders"`, instance 1..N.
- **8-occurrence limit** per responder per record (`assign_1`…`assign_8`, REDCap's limit). Over 8 → drop
  "Not Seen" alerts first (latest first), then keep the first 8 by priority (position 1 always kept). Over 15
  alert duplicates → split into extra records (`alertref` `12345`, `12345_2`, …).
- Clinical fields with value `FALSE` are blanked for REDCap.
- Phones: `+61` / `61` prefix → `0` (`fix_au_phone()`).
- Dates out as `dd/mm/yyyy HH:MM:SS`; GoodSAM times are `Australia/Sydney`.

### Changing REDCap fields

Update all of these in `GS2RCAPI.py`: `OUTPUT_COLUMNS` (~line 783), `ALERT_DUPLICATE_FIELDS`,
`RESPONDER_DUPLICATE_FIELDS`, `amap` / `rmap` inside `main()`, `BASE_REQUIRED_DEFAULTS` /
`RESP_REQUIRED_DEFAULTS` (~line 1670). On upload, columns not in the REDCap project are silently
dropped (`get_redcap_fieldset()`), so a typo won't error — check the upload count.

## Running

```bash
pip install -r requirements.txt
```

Build a CSV from the API (OAuth client — preferred):
```bash
python GS2RCAPI.py --client-id ID --client-secret gsk_... \
  --start-date "2026-11-01 00:00:00" --end-date "2026-11-01 23:59:59" \
  --start-id 1000 --out 261101.csv
```
Legacy login: `--username EMAIL --password PASS`. All four credentials can also come from env vars
`GOODSAM_USERNAME`, `GOODSAM_PASSWORD`, `REDCAP_API_URL`, `REDCAP_API_TOKEN`. A `gsk_...` value in `--password` is auto-detected as a
client secret. `GOODSAM_CLIENT_ID` / `GOODSAM_CLIENT_SECRET` env vars also work (keeps secrets off the
command line).

Build from CSVs: `python GS2RCAPI.py --alerts Alert.csv --responders Responder.csv --start-id 1000 --out out.csv`

Upload an existing CSV:
```bash
python GS2RCAPI.py --upload-input out.csv --out out.csv \
  --redcap-url https://SERVER/redcap/api/ --redcap-token TOKEN
```

Other flags: `--redcap-batch-size` (CLI default 100; GUIs pass 500), `--redcap-insecure`,
`--redcap-event-name`, `--no-save-api-json`. There is **no** `--verbose` flag.

GUIs: `python GS2RCAPI_GUI.py` (ADV) or `python GS2RCAPI_GUI_Lite.py` (LITE). Credentials are stored with
`keyring` (Windows Credential Manager) under `GoodSAM_ETL` and `GoodSAM_ETL_REDCAP`.

### Streamlit web app (`app.py`)

```bash
pip install -r requirements-app.txt
python -m streamlit run app.py
```
Opens at http://localhost:8501. Tabs: **Daily run** (= LITE button), **Custom date range** (= ADV build,
API or CSV), **Upload a CSV**. Credentials come from `.streamlit/secrets.toml` or env vars
(`GOODSAM_USERNAME`, `GOODSAM_PASSWORD`, `REDCAP_API_URL`, `REDCAP_API_TOKEN`); anything missing is typed
in the sidebar for that session only. Set `APP_PASSWORD` whenever others reach it over the network.

- Each browser session writes to its own temp folder; "Clear files" deletes it, and folders older than
  12 h are swept. Raw API JSON is **off** by default.
- The engine is run as a subprocess (not `main()` in-process) so concurrent sessions don't share `sys.argv`.
  Credentials go in the environment and are masked in the displayed log.
- In CSV mode the app strips GoodSAM credentials from the subprocess env — otherwise the engine would use
  the API instead of the uploaded files.
- `APP_VERSION` near the top of `app.py` is shown on the page — bump it (`YYYY.MM.DD-n`) on every pushed change.
- REDCap is always reached **directly**: `bypass_proxy_for()` adds its host to `NO_PROXY` (inherited by the engine
  subprocess). With `HTTPS_PROXY` set, the NSW Health proxy answers REDCap with a bare "403 Forbidden" page.
  `REDCAP_USE_PROXY=1` turns this off.
- **Manual import mode:** if REDCap's web server refuses the API with a bare HTML 403 (`redcap_blocked()`), Daily run
  switches to building the file only (user enters next record ID + start day) and shows Data Import Tool steps.
  `REDCAP_MANUAL=1` starts in that mode. REDCap blocks cloud servers (Streamlit Cloud, Oracle Sydney).
- Never use `st.stop()` inside a tab — it stops the whole script and hides the other tabs.
- "Now" is NSW time (`Australia/Sydney`) regardless of the server's timezone.
- **Streamlit Community Cloud doesn't work**: REDCap rejects its (US) servers. `on_streamlit_cloud()` still makes
  saved Secrets require `APP_PASSWORD` there. Current interim hosting: Sam's PC + ngrok (see `TODO.md`); long term see `HOSTING.md`.

### Building the executables

```bash
python build_release.py --version 2026.11.21
```
`--skip-deps` skips the pip check; `--skip-build` re-packages existing builds. Output goes to `release/`
(folder + zip). Default is **one folder per app** (`GS2RC-LITE\GS2RC-LITE.exe` + `_internal\`): one-file builds
unpacked ~530 files to a temp folder on every launch and antivirus on managed PCs scanned them each time, so the
apps took ~5 minutes to open. `--onefile` still gives the old single .exe. Run it with the Python you want
(`py build_release.py …` works; PyInstaller is called via `sys.executable`).

Users must right-click the zip → Properties → **Unblock** before extracting, or SmartScreen blocks the exe.

## Output files

Written next to `--out` (GUIs: next to the `.exe`, or `Documents\GoodSAM_ETL` if that's read-only):

| File | Contents |
|---|---|
| `<name>.csv` | REDCap import (LITE names it `yymmdd.csv` for the previous day) |
| `<name>_master_responder_list.csv` | Deduplicated responder directory |
| `welreq_followup.csv` | Responders with `welreq=true` — **fixed name, overwritten each run** |
| `_debug/alerts_api.json`, `responders_api.json`, `responder_directory.json` | Raw API responses (unless `--no-save-api-json`) — full PHI |

## Networking (see `TODO.md` for current status)

- GoodSAM: `https://goodsamgateway.org/reporting/`; OAuth token at `/oauth/token`
  (override with `GOODSAM_OAUTH_TOKEN_URL`); directory URL override `GOODSAM_RESPONDER_DIR_URL`.
- **OAuth token failures are deliberately not retried** — repeated failures block the IP for 4 h. The web app
  also pauses GoodSAM steps for 10 min after a 401/`invalid_client` (lock file in the temp dir, shared by all
  sessions). `check_goodsam_login()` = one-shot login test (sidebar → Connection check → Test GoodSAM login).
- `GOODSAM_REPORTING_URL` overrides the reporting base URL (used for testing against a fake server).
- GoodSAM calls use `ssl=False` (cert verification off; TLS still used).
- `truststore` is injected at import so `requests` uses the Windows certificate store.
- Proxy: the GoodSAM fetch tries, in order, `GOODSAM_PROXY` → env/IE proxy → WinHTTP proxy
  (`_read_winhttp_proxy()`) → direct, logging each attempt. Python can't read PAC files.
  The REDCap upload path (`requests`) does **not** use this logic yet.

## Gotchas

- `asyncio.run()` is used inside `main()`; GUIs run it on a worker thread.
- When frozen, GUIs call `BUILDER.main()` in-process with `sys.argv` swapped and stdout captured, so output
  appears only when the step finishes. Unfrozen, they run `GS2RCAPI.py` as a subprocess and stream it.
- The GUIs show the command line in their console with secrets masked (`mask_secret_args()`); when they run the
  engine as a subprocess, secrets go via env vars (`secrets_to_env()`), not argv. They delete their own output
  files older than 14 days on start-up (`cleanup_old_outputs()`); raw API JSON is off by default.
- `GS2RCAPI_GUI.py` contains an unused "basic" tab code path (`basic_*` functions). Its
  `basic_run_auto_pipeline()` checks the return value of `_basic_run_cli()`, which returns `None`,
  so it would stop after starting the build. Use the LITE GUI for the automated run.
