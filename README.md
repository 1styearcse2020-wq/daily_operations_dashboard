# Daily Operations Dashboard

An internal Streamlit app that shows today's operational data from the iLink Oracle
reports. The database is queried on a schedule (once a day by default); the results
are saved as CSV files in `data/` and every user reads those files.

> **Verification status:** The code passes static checks and unit and UI tests
> that use test doubles. **Database connectivity, credentials,
> network reachability and production data have NOT been verified.** Until a real
> query succeeds, every source shows **Not Verified**. Work through the checklist at
> the end of this file in VS Code.

## What came from the original backend (`BE Code Sample.py`)

| Original | Where it lives now |
|---|---|
| `oracledb.connect(user, password, dsn)` with `call_timeout = 120000` | `src/backend/connection_manager.py` (pooled SQLAlchemy engine using the `oracle+oracledb` thin driver). The 120 s timeout is now `query_timeout_seconds: 120` in `config/databases.yaml` |
| `QUERIES` dict (4 × `SELECT * FROM ilink.<table>`) | `config/queries.yaml`, with the SQL **unchanged** |
| `fetch_and_save_data()` → `data/<report>.csv` | `src/backend/existing_logic_adapter.py` (CLI, same file names, full table, `index=False`) |
| Hard-coded `DB_USER` / `DB_PASSWORD` / `DB_DSN` | **Removed.** Now env vars `ILINK_DB_*` in the protected `.env` |
| `print()` and a catch-all `except` | Rotating log file `logs/dashboard.log` with secret redaction. Each report fails on its own |

The original had **no date filter, status, count or timestamp
column**. Nothing was invented to fill those gaps. See "Configuration TODOs" below.

**Security note:** the original file contained a plaintext database password. Rotate
that password, and use a **read-only** account for this dashboard.

## Architecture

```
app.py (shell)                               theme CSS, logo, header, navigation, footer
Streamlit pages (views/*.py)                 no drivers, SQL, credentials or colours
   │  report panels per screen                src/layout.py + src/report_panels.py (config/layout.yaml)
   │  load_page_data() / get_provider()      src/dashboard_cache.py (process cache, TTL 5 min)
   ▼
DataProvider (ABC)                           src/data_provider.py
   ▼
BackendDataProvider                          src/backend_data_provider.py  (ThreadPoolExecutor)
   ├─ CsvCache (data/<report>.csv, refresh schedule, locks)  src/csv_cache.py
   ├─ QueryService ─ DatabaseManager ─ ConnectionManager      src/backend/
   ├─ existing_logic_adapter (original CSV export)            src/backend/existing_logic_adapter.py
   └─ data_transformer (standard model, KPIs, filters)        src/data_transformer.py
```

* Each query runs on its own thread. A failure is recorded,
  logged in full to `logs/dashboard.log`, shown to users as a sanitized summary such
  as `ORA-01017: Invalid username or password`, and does not stop the other sources.
* Only `DashboardData` is cached. It holds DataFrames and sanitized status objects.
  Connection pools, passwords and tokens are never cached.
* **Refresh Data** reruns the app and reuses cached data while it is still valid.
  **Force refresh** re-reads the CSV files. Neither queries the database outside the
  refresh schedule (see "Database refresh schedule" below).
* Time window: `start_of_day <= ts < end_of_day` in **Asia/Kolkata**, configurable
  through `app.timezone` or the `DASHBOARD_TIMEZONE` env var. The original code had
  no timezone handling. Oracle `DATE` values carry no timezone, so the app binds local
  naive datetimes (`bind_naive_datetimes: true`).

## Setup (Windows / VS Code, Python 3.12)

```powershell
cd daily_operations_dashboard
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
# Edit the existing .env and set the ILINK_DB_* values
```

macOS / Linux: `python3.12 -m venv .venv && source .venv/bin/activate`, then edit
the existing `.env` and set the `ILINK_DB_*` values.

## Run

```powershell
python -m pytest -q                                    # unit + UI tests (no real DB)
python -m src.backend.existing_logic_adapter --describe # list real columns per report
python -m src.backend.existing_logic_adapter            # original CSV export to data/
python -m src.auth.manage list-users                    # the starting accounts (see Sign-in)
streamlit run app.py                                    # sign-in page at http://localhost:8501
```

## Test without a database (CSV mode)

CSV mode loads the same four files that the original script wrote. It never opens a
database connection, so the `ILINK_DB_*` values are not needed (oracledb isn't even imported).

1. Put the file(s) you have in the `data/` folder of the project, named exactly
   `task_day.csv`, `task_night.csv`, `task_performance.csv` or `nonfield_order.csv`.
   **You only need the ones you have.** A missing file just skips that report, which
   shows as Disabled with "Skipped: no <file>". Set `csv_required: true` in
   `config/ui_config.yaml` if you want a missing file to count as Failed instead.
   To keep them somewhere else, set `CSV_DATA_FOLDER` in `.env` (an absolute path, or one relative to the project root).
2. CSV mode is the default (`data_source_mode: "csv"`). If your `.env` has `DATA_SOURCE_MODE=db`, change it to `DATA_SOURCE_MODE=csv`.
3. Run `streamlit run app.py`.

Every page shows a "CSV test mode" banner. Each report's status is **CSV Loaded**,
not Healthy, and the database itself stays **Not Verified**. The date filter,
`max_rows`, the column settings and the CSV encoding (UTF-8, with a cp1252 fallback
for files saved from Excel) work just as they do in DB mode. To go back to Oracle,
set `DATA_SOURCE_MODE=db`.

### The four daily report CSVs

`data/` ships with one CSV per report (copies in `sample_data/` for the tests),
transcribed from the four daily report images of 26-Nov-2026, so CSV mode works
straight away:

| File | Report (SQL) | Shown as |
|---|---|---|
| `task_performance.csv` | `ilink.TASK_PERFORMANCE_REPORT_NEW` | NOKIA TASK PERFORMANCE (Overall) |
| `task_day.csv` | `ilink.TASK_PERFORMANCE_DAY_REPORT` | NOKIA DAY TASK PERFORMANCE |
| `task_night.csv` | `ilink.TASK_PERFORMANCE_NIGHT_REPORT` | NOKIA NIGHT TASK PERFORMANCE |
| `nonfield_order.csv` | `ilink.nonfield_order_report` | NOKIA OSS NON FIELD ORDER REPORT |

The transcription was cross-checked: on every row, the buckets + Failed = Total, and
Day + Night = Overall for every count column. Replace the files with newer exports
of the same columns to refresh.

`data/previous/` ships the same four reports for **24-Nov-2026** (D-2), transcribed
from the second set of images and cross-checked the same way. They are the
previous day that the MTD colours compare against. Percentages in the task reports are plain numbers
(`96.75` means 96.75%).

## Daily report tables

Each report is shown as **one table**, laid out like the image that is shared each
day (no graphs). **Nokia Dashboards** (under **Nokia OSS** in the side panel)
shows all four tables on one page.

**Row and column order** follow the daily report emails (Overall, DAY and NIGHT):
columns Node TYPE, Nodes, FTD%, MTD%, < 1 Sec ... > 30 Min, Failed, Failed FTD%,
Failed MTD%, Total, and rows BRAS, GIS FTTH DB, GIS, GIS COPPER DB, TAS ... SOLACE
NOTIFICATION. The order comes from `columns:` and `row_order:` in the `x-task-table`
block of `config/queries.yaml`, not from the order the database returns, so a
`SELECT *` that comes back in another order is still shown the same way. Column
names are matched ignoring case, spaces and underscores (`<1_Sec` = `< 1 Sec`). A
node that is not in `row_order` is shown at the end, with a note under the table.

Report Breakdown still shows one at a time with headline numbers and a CSV
download. **Overview** shows the report fetch status: how many reports were
fetched successfully, how many are pending (not fetched yet, for example a CSV
file that has not arrived) and how many failed, with one row per report, plus
the task totals for today. Nokia Dashboards is defined in
`config/layout.yaml` (`section: Nokia OSS`, `view: stacked`; `view: tabs` shows one report per tab). The layout (title, columns in order
with their headers, percent columns, colour rules, fixed highlights, footer) is
the `table:` block of each report in `config/queries.yaml`.

**Colours (Overall, Day, Night):**

| Cell | Green | Orange |
|---|---|---|
| FTD% | FTD% >= MTD% | FTD% < MTD% |
| MTD% | today's MTD% >= D-1 MTD% | today's MTD% < D-1 MTD% |
| Failed FTD% | Failed FTD% <= Failed MTD% | Failed FTD% > Failed MTD% |
| Failed MTD% | today's Failed MTD% <= D-1 | today's Failed MTD% > D-1 |

Until D-1 exists for a row, MTD% takes the FTD% colour and Failed MTD% takes the
Failed FTD% colour, which is exactly how the daily images are coloured. Blank
values are never coloured. **Non-field order:** add up the `TOTAL_FOR_DAY IN %` cells from
`< 1 Sec` to `16-30 Sec` and the same cells of `TOTAL_FOR_THE_MONTH IN %`. If the day
sum is less than the month sum, the day row's action type and `< 1 Sec` to `16-30 Sec`
cells are orange, otherwise green (equal is green). The month row's cells up to
`16-30 Sec` are always yellow. This is the `compare_to:` setting under `highlights:`.

**Dates:** the reports always show **D-1**. Run on 26 Nov, the data is for 25 Nov,
and its MTD is compared with **24 Nov** (D-2 of the run date). Set by
`report_day_offset: 1` in `config/ui_config.yaml`.

**Previous-day data (stored locally):**
* In DB mode every database fetch also saves each report table to
  `data/history/<data date>/<report>.csv` (the last fetch of the day wins). The next
  day that file is the previous day.
* If there is no history file for that day, `data/previous/<report>.csv` is used
  instead. In DB mode the app fills it: when a new day's fetch replaces
  `data/<report>.csv`, the old file is moved there first (backup). In CSV mode you
  place it by hand (its files don't change by themselves, so it never writes history).
* Rows are matched on Node TYPE + Nodes. A row with no D-1 match falls back as above.
* On the 1st of a month there is no D-1 comparison (MTD restarts).
* Day folders older than `history_keep_days` (45) are deleted. Folders are set in
  `config/ui_config.yaml` or with `HISTORY_FOLDER` / `PREVIOUS_DAY_FOLDER` in `.env`.

Under each table the page says which D-1 was used, or that none was found yet.

**Totals:** Day and Night are parts of Overall (Overall = Day + Night), so only the
Overall report counts in the Overview totals (`in_totals: false` on the others).

## Database refresh schedule (DB mode): users read CSV files

To export historical raw task rows for the previous 90 full days, run
`python scripts/export_nokia_task_history.py` from the project root. It uses the
Oracle connection settings in `.env` and writes only `task_performance.csv` under
each date folder in `data/task_message_history/`. Export the shift reports separately
when needed with `--report task_day` or `--report task_night`; shift rows are classified
by `RECEIVED_TIME` (08:00-20:59 day, 21:00-07:59 night). `nonfield_order` is not
included because its current report source has no historical date filter.

In DB mode **every** SQL report in `config/queries.yaml` is served from a CSV file in
`data/` (`data/task_performance.csv`, `data/task_day.csv`, ... the same files CSV mode
reads). The database is queried only when the report's **refresh window** has passed:

| `refresh_frequency` | Database queries per report |
|---|---|
| `1d` (default) | once a day: the first load after `refresh_start_time` (00:00) |
| `12h`, `4h`, `1h`, `30m` | once per window: 00:00, 04:00, 08:00 ... for `4h` |
| `2d`, `1w` | once every 2 days / week |
| `0` | every load (no caching, not recommended) |

Set it in `config/ui_config.yaml` (`app.refresh_frequency`) or with
`DATA_REFRESH_FREQUENCY` in `.env`. One report can have its own value with
`refresh_frequency:` under that report in `config/queries.yaml`. If the report tables
are filled by a job in the morning, set `refresh_start_time: "06:00"`
(`DATA_REFRESH_START_TIME`) so the day's window starts after the job.

How it works (`src/csv_cache.py`):

1. The first load in a new window, by any user, runs the query and writes
   `data/<report>.csv` (atomically: a temp file renamed over the old one, so nobody
   reads half a file). When and for which day it was fetched is kept in
   `data/.refresh/<report>.json`.
2. Every other load, by every user and every app process, reads the CSV. Overview
   shows "From the CSV fetched ...; next DB refresh ..." against each report, and a
   **Next DB refresh** figure.
3. **One refresh at a time.** If several users arrive when a window opens, only one
   runs the query (a thread lock inside the app plus a lock file
   `data/.refresh/<report>.lock` across app processes). The others wait for it (up to
   `fetch_lock_wait_seconds`, 60) and then read the new CSV. If it takes longer they
   are shown the current CSV. A lock file left by an app that was stopped (Ctrl+C,
   crash) is removed when the app starts again, or after 10 minutes on Windows.
   **The page never waits for the database for more than `fetch_wait_seconds` (45).**
   Every query runs on a background (daemon) thread: if it is still running after
   45 s, the page shows the last CSV with "Still fetching from the database", the
   query finishes in the background and writes the CSV, and the next click shows it.
   Stopping the app with Ctrl+C is never held up by a running query. Every Oracle
   round trip, including the connection check, is limited to `query_timeout_seconds`.
4. **The database fails?** The last CSV is shown, marked as stale (status Warning,
   "Showing the last saved data (date)"), and the report is listed under System
   Highlights > Failed to fetch. The DB is tried again after `refresh_retry_seconds`
   (900 = 15 min), not on every click. With no CSV at all the report shows Failed.
   **Refresh pending mark.** Whenever a report shows older CSV data because its
   latest refresh has not happened (the DB failed, the fetch is still running, or
   another user is fetching it), every screen shows a "⏳ Latest data refresh pending"
   banner under the title, and the report itself carries an orange mark above its
   table with when the data was fetched and which day it is for, e.g. "fetched
   30 Nov 2026 00:05, data for 29 Nov 2026". Overview lists it as "Refresh pending".
   The mark goes away by itself once the new data is in.
5. **No rows returned** (e.g. the report table is not filled yet): nothing is
   overwritten, and the query is tried again after `refresh_retry_seconds`.
6. **Previous day backup.** When a new day's data replaces `data/<report>.csv`, the
   old file is first copied to `data/previous/<report>.csv`. A CSV in `data/` that
   the app did not fetch itself (for example the sample files) is queried the first
   time DB mode runs, and is not copied to `data/previous/`.

**Fetching again from the database.** The **Fetch reports from database** button
(side panel, and on System Highlights) queries every report now and overwrites the
CSV files, for example after a data fix. **Refetch** on System Highlights does the
same for failed reports only, without waiting for the retry time. Everyone sees the
new data on their next load. Each use is written to the audit log. By default only
**Admin** has the button; give it to another role in **Users & roles > Roles &
responsibilities** under "Data refresh (sidebar) > Fetch reports from database"
(`data_refresh.database` in `config/roles.yaml`). The button does not show in CSV mode.

CSV mode is unchanged: the files are read as they are and the database is never
contacted.

## Summary reports (task_performance, task_day, task_night)

The three task performance reports (`task_performance.csv`, `task_day.csv`,
`task_night.csv`) are **pre-aggregated**, with one
row per node. It has no row-level status or timestamp. `config/queries.yaml` maps it
with `report_shape: summary`:

| Dashboard value | Taken from |
|---|---|
| Total | sum of `TOTAL` |
| Failed | sum of `Failed` |
| Successful | `TOTAL − Failed` |
| Pending | not reported, so shows "—" |
| Latency distribution | the `<1_Sec` … `>30Min` bucket columns, in that order |
| Node metrics | `FTD%`, `MTD%`, `Failed_FTD%`, `Failed_MTD%`, shown as delivered |

Data-quality rules:
- A node that appears more than once is **not merged**. Each occurrence is shown as
  `<node> (row N)` and flagged.
- Blank percentages stay blank and are flagged. They are never recalculated.
- Every row is checked that `sum(buckets) + Failed == TOTAL`, and any mismatch is flagged.
- There is no hourly trend for this report, because it has no timestamp column.

The **Report Breakdown** page shows totals, per-node volume and failures, the latency
distribution for all nodes or one node, and the node table with a CSV download.

## Configuration TODOs (needed for full KPIs)

You can see the real column names by running `--describe`. Then edit `config/queries.yaml`
for each report:

| Setting | Effect when set | Behaviour when unset (current) |
|---|---|---|
| `date_filter.enabled` + `column` | Wraps the original SQL: `SELECT * FROM (<sql>) q WHERE q.COL >= :start_of_day AND q.COL < :end_of_day` | Returns **all rows**, as the original did. The KPI says "no today-filter configured" |
| `timestamp_column` | Fills record_date and record_time, and drives the hourly trend and the date and time filters | Hourly chart shows a configuration note |
| `status_column` (+ `status_mapping`) | Fills the Successful, Failed and Pending KPIs and the status chart | KPIs show "—" with "status column not configured" |
| `count_column` | Counts rows of aggregated reports by this value | Each row counts as 1 |
| `allowed_identifiers` | Allowlist for the date-filter column | Allowed, with a startup warning |

Identifiers are checked against a strict regex and the allowlist. They are never bound
as values, and user input never reaches SQL. Startup validation rejects non-SELECT
SQL, multiple statements, unknown sources, unbound `:params` and credential keys
written directly into YAML.

## Sign-in, roles and users

Every visit starts at the **Sign in** screen. After signing in, the sidebar shows only
the screens the user's role allows, and the first screen they may open is shown.

**Flow**
* Wrong username or password gives one message for both (it never says which was wrong).
* After 5 failed attempts the account is locked for 15 minutes (an Admin can unlock it
  sooner). Both numbers are in `config/auth.yaml`.
* New users and password resets get a **temporary password**, shown once to the Admin.
  At the next sign-in the user must set their own password (12 to 50 characters, a
  letter and a number, not containing the username, not a common password) before any
  other screen opens.
* After 15 minutes without activity the next click returns to the sign-in screen.
* Changing a role, disabling an account, resetting a password or "Sign out of all
  devices" ends that user's open sessions on their next click.
* Reloading the browser tab also asks you to sign in again (Streamlit keeps the
  session in the open tab only).

**Roles and responsibilities** (`config/roles.yaml`). Access works at two levels:
the **page** in the left navigation and the **sub-tabs** in the bar under the page
title (for example Overview > Key figures, Charts, Report panels). Each role gives each
page and sub-tab one level:

* **View & edit**: see it and use its buttons (download, refetch, refresh, manage users)
* **View only**: see it; its buttons are hidden
* **No access**: hidden. A page with No access disappears from the navigation with all
  its sub-tabs.

| Role | Default access |
|---|---|
| L1 | View only on every page and sub-tab (all tables and charts); can press Refresh Data. No downloads, refetch or Users & roles. |
| L2 | View only everywhere, plus View & edit on the download sub-tabs, System Highlights > Failed to fetch (refetch) and Data refresh (incl. force refresh). |
| Automation | Same as L2 (change it on Users & roles if their work differs). |
| Admin | View & edit on everything, including **Users & roles**. |

**Each person: role + responsibilities.** When an Admin adds or edits a user they:

1. pick the **role** (L1, L2, Automation or Admin), which pre-ticks that role's default
   responsibilities, then
2. tick or untick **View** and **Action** for each page sub-tab for this person only.
   Action also gives View. "Action allows" says what Action unlocks on that sub-tab
   (download, refetch, refresh, manage users); sub-tabs without one are view only.
   A page shows in the side panel when at least one of its sub-tabs is ticked.

The Users list shows "L2 defaults" or "Custom · N changes" for each person. Only the
ticks that differ from the role are stored with the user (column `responsibilities`),
so when a role's defaults change, everyone who wasn't customised follows them. Saving
a new role or new ticks signs that person out everywhere so it applies at once, and
every change is written to the audit log. Admins always have every responsibility and
can't change their own.

**Role defaults:** **Users & roles > Roles & responsibilities** shows View / Action
checkboxes per sub-tab for each role. **Save defaults** writes `config/roles.yaml` and
records each change in the audit log. The file can also be edited by hand: keys are
`"*"` (default), `<page>` or `<page>.<sub-tab>`, values `edit` (= Action), `view` or
`none`; its header lists every page and sub-tab. The Admin role always keeps
everything on Users & roles.

Every page, sub-tab and button checks the person's level on the server each time it
runs; hiding a menu item is only a convenience. Custom screens from
`config/layout.yaml` appear as extra pages with one sub-tab, Report panels.

**Users & roles screen** (Admin): add users with their role and responsibilities, edit
them, enable/disable, unlock, reset passwords, sign users out everywhere, set the role
defaults and read the audit log (sign-ins, failures, lockouts and every admin change,
kept 365 days). An Admin cannot change their own role or disable themselves, and the
last Admin cannot be removed.

**Where users are stored** (`USER_STORE_MODE` in `.env`):

* `csv` (default for now): `data/user_accounts/users.csv` and `data/user_accounts/audit_log.csv`.
* `db`: tables `DOD_USERS` and `DOD_AUDIT_LOG` in the database named by the
  `USERS_DB_*` variables (Oracle, MySQL or PostgreSQL; use a writable account, not the
  read-only report account). The app creates the tables on first use (and adds the
  `responsibilities` column to an older `DOD_USERS`), or a DBA can run
  `sql/user_store_oracle.sql`. `python -m src.auth.manage init-db` checks the connection.

Both stores keep only password **hashes** (PBKDF2-HMAC-SHA256, 600,000 iterations, a
random salt per password, standard library only, so no new packages to install).

**Starting accounts (CSV store).** The project ships `config/users_seed.csv` with four
accounts. The first time the app runs, it copies them into `data/user_accounts/`
(only when that folder has no `users.csv` yet, so your own changes are never
overwritten).

| Username | Role | Starting password |
|---|---|---|
| `admin` | Admin | `Start#Dash2026` |
| `l1.user` | L1 | `Start#Dash2026` |
| `l2.user` | L2 | `Start#Dash2026` |
| `automation.user` | Automation | `Start#Dash2026` |

Each account must set its own password at first sign-in, so the starting password
stops working once used. The file holds only password hashes. Sign in as `admin` and
add the real people from **Users & roles**; disable the sample accounts you don't need.

**Locked out or lost the Admin password?** Put the starting accounts back:

```powershell
python -m src.auth.manage reset-users
```

This moves the current `data/user_accounts` folder to `data/user_accounts_backup_<time>`
(nothing is deleted) and copies the starting accounts in again. Restart the app.

An older copy kept users in `data/users`; that folder is no longer used and can be
deleted.

**Other commands:**

```powershell
python -m src.auth.manage list-users      # usernames, roles and status
python -m src.auth.manage create-admin    # only when no Admin exists (e.g. a new DB store)
```

## Settings (Admin only)

**Settings** is in the Administration section of the side panel, under Users & roles.
Only the Admin role sees it; other roles never do, whatever their permissions say.

**Left navigation** tab: turn each page on or off in the side panel, for every user
(admins too). Press **Save changes**; everyone sees the new side panel on their next
click. **Discard changes** and **Show all pages** undo unsaved edits.

* A hidden page cannot be opened from a link or bookmark either.
* Hiding System Highlights also hides its button in the header.
* Hiding Overview makes the first shown page the start page.
* Settings itself is always shown to admins, so a hidden page can always be turned back on.
* Role permissions still apply: a shown page appears only for roles allowed to view it.
* Every save is written to the audit log ("Changed left navigation").

The choice is saved in `config/app_settings.yaml` (created on the first save; no file
means every page is shown). You can also edit it by hand:

```yaml
navigation:
  hidden_pages: [detailed_data, source_health]
```

Page keys: overview, db_monitoring, detailed_data, source_health, report_breakdown,
nokia_live, nokia_jobs, system_highlights, user_management, and any screen key from
`config/layout.yaml` (e.g. nokia_dashboards). Saving a setting does not reload the report data.

## Order Status (below Overview)

Look up the status of one or many orders in **Siebel, Atom, Nokia and Airtel Works**.
Paste order numbers into the box (comma, space, semicolon or one per line; quotes such as
`'21-183452052555'` are optional) and press **Get status**. Repeats are removed, entries that
are not order numbers are skipped with a warning, and more than **50** orders (`max_orders`)
shows an error and runs nothing. The result is one table: Order Number, Siebel, Atom, Nokia,
Airtel Works. A cell shows the status, `Not found`, `Not set up` (system not configured yet)
or `Error: ...` (that system failed; the others still show).

* Systems, SQL and column order: `config/order_status.yaml`. Each system's SQL must return
  `ORDER_NUMBER` and `STATUS` (optional `UPDATED_AT`: when an order has several rows the newest
  is shown) and contain `{order_numbers}` where the list goes. It is replaced by bind
  variables (`:o1, :o2, ...`), so order numbers are never pasted into the SQL.
* Connections: `siebel_db`, `atom_db`, `nokia_db`, `airtel_works_db` in
  `config/databases.yaml`, values in `.env` (`SIEBEL_DB_DSN`, `SIEBEL_DB_USERNAME`, ...).
* **The four queries and connections are placeholders** (`enabled: false`). Put in the real
  SQL and connection, then set `enabled: true` on both the system and its database.
* CSV mode: each system is read from `<csv_folder>/order_status/<system>.csv` instead.
* Roles: page key `order_status`, sub-tab `lookup`. View lets a role look up orders;
  View & edit also allows the CSV download (Admin by default). Admins can hide the page on
  Settings > Left navigation.

## Nokia OSS section: Dashboards, Live, Jobs

The Nokia OSS section of the side panel has three pages:

* **Nokia Dashboards**: the four daily report tables (unchanged, `config/layout.yaml`).
* **Nokia Live**: live reports, laid out like the daily report tables: **CDFEE**
  (pending requests per request type and error bin, with a Total row) and **Complete
  Order Count for Day Status** (`SELECT * FROM ILINK.ORDER_COUNT`, newest day first)
  and **Non-Field Orders** (today's CHANGE / CHANGE_LL_NUMBER / CHANGE_TECH_PLAN /
  CHANGE_OWNER rows of `ilink.order_stage` with their received time; every column the
  query returns, newest request first; `table.columns: []` means "all columns").
  All three are in `config/queries.yaml` (SQL unchanged) with `refresh_frequency: "15m"`:
  the DB is queried at most every 15 minutes, everyone reads the saved CSV in between.
  The page shows when the data was fetched. Which reports appear: `screens.nokia_live`
  in `config/layout.yaml`. New table options used by the order count:
  `date_columns` (shown as 02-Dec-2026) and `sort: {column: REC_DATE, order: desc}`.
* **Nokia Jobs** (`views/12_Nokia_Jobs.py`, page key `nokia_jobs_v2`), sub page
  **Order Repush**: the Atom vs Nokia reconciliation and FlowOne repush.
  **Current activity**: the repush running now or waiting to start, with who started
  it, since when, From / To, and what the script is doing now (fetching Atom
  orders, Nokia batch n of m, repushing order n of m); refreshed every 5 seconds. A
  repush still waiting to start can be cancelled (View & edit).
  **Start a repush**: From / To date and time pickers (End cannot be earlier than
  Start, the script's own check). **Only one repush can wait or run at a time, for
  all users**: while one is active, Start repush is off and the page says who started it
  and when. The check is made again on the server under a lock file shared by every app
  process (`data/.jobs/requests.lock`), so two users pressing Start together cannot both
  start one. A run left behind by a stopped app stops counting after the job's
  `timeout_minutes` (240).
  **Repush history**: every repush of the last `lookback_days` with Started, Finished,
  Duration, Started by, From, To, Mode, Status, Atom orders, Missing in Nokia, Repushed
  and Message, plus the four result CSVs of a picked run, with downloads (View & edit).
* **Nokia Jobs (Backup)** (`views/10_Nokia_Jobs.py`, page key `nokia_jobs`, address
  `nokia-jobs-backup`): the first Nokia Jobs page, kept unchanged. All jobs the app runs
  on a schedule and their results, in three sub-tabs.
  **Jobs today**: key figures (Jobs scheduled, Succeeded, Failed, Missed, Running /
  not due yet), filters by type and status, and one row per job (schedule, status,
  last run, duration, runs today, next run, message). Failed and missed jobs come
  first. The scheduler's state is shown on top; View & edit can **Run now** (audited).
  **Run history**: every run of the last `lookback_days`, per job, with what started
  it; View & edit can download it as CSV.

The **Overview** starts with **Programs**: one card per program. The Nokia OSS card
shows reports fetched, tasks today and Failed %, today's jobs (scheduled, succeeded,
failed, missed) and links to the Nokia pages. A page hidden on Settings, or not allowed
for the role, is left out of the card.

### Jobs are coded in the app (in-app scheduler)

* **Job code**: `src/job_tasks.py`, one function per task, registered with
  `@task("name")`. It returns a short message; raising an exception marks the run
  Failed with the exception text.
* **Job list**: `config/jobs.yaml`: `id`, `name`, `type` (cron or automated),
  `schedule` (5-field cron, e.g. `*/15 * * * *`, `0 6 * * 1-6`; leave out for a job
  that only runs with Run now), `task`, `options`, `timeout_minutes`, `enabled`.
* **Scheduler**: `src/job_runner.py` starts with the app (a background thread, on the
  first page load). Every `scheduler.poll_seconds` it starts the jobs that are due and
  the ones asked for with **Run now**. Only one app process runs jobs (lock file with a
  heartbeat; another process takes over if it stops). A job never runs twice at once.
  A start missed while the app was down is not run late; the page shows **Missed**.
  To run the scheduler on its own (e.g. as a Windows service): `python -m src.job_runner`;
  one job now: `python -m src.job_runner --run nokia_reports_load`.
* **Run record**: every run is one row in `job_runs.csv` in the CSV folder (`data/`):
  `JOB_ID, START_TIME, END_TIME, STATUS, MESSAGE, TRIGGER` (schedule, Run now by
  <user>). A run in progress is a marker in `data/.jobs/running/`. Runs older than
  `record.keep_days` are removed by the `job_runs_prune` job.
* **Built-in jobs**: Nokia daily reports load (06:15), Report history clean-up (01:30),
  Job run record clean-up (01:45), Scheduler heartbeat (hourly; a Missed heartbeat
  means the app was down).
* Each job's status: **Running**, **Missed** (a start passed more than
  `grace_minutes` ago with no run), **Failed** / **Succeeded** (latest run),
  **Not due yet** (no start has passed today), **Disabled**.
* Demo data: `python -m src.job_runner --sample` writes a sample run record.

### Atom vs Nokia reconciliation and FlowOne repush (on demand)

The script is **`scripts/atom_nokia_repush.py`**. Its reconciliation/push workflow is
unchanged: it checks Nokia in batches, refreshes the FlowOne token when needed, and
writes four CSVs. Connection settings and credentials are read from the project
`.env` file or process environment variables; the default `REPUSH_DRY_RUN=false`
preserves the existing live-push behavior.

* **From / To** come from the date and time pickers on **Nokia Jobs > Order Repush**
  (or **Nokia Jobs (Backup) > Jobs today > Run a job now**) and are passed to
  `main(start_dt, end_dt)` in the script's format (17-NOV-26 01:00:00 PM). Run from a
  terminal (`python -m scripts.atom_nokia_repush`) it still asks for them.
* **`REPORT_DIR`** is **`reports/repush/`** in the app folder (was
  `/Data/techops_reco/Prayatna/`). The script writes its four CSVs there as before.
* **Environment configuration** uses `REPUSH_ATOM_DB_*`, `REPUSH_NOKIA_DB_*`,
  `REPUSH_FLOWONE_*`, and `REPUSH_DRY_RUN` in the server's protected `.env` file or
  process environment. Do not commit `.env`; restrict read access to the dashboard
  service account. Missing required settings stop the run and name the missing
  variable without printing its value.

The app only calls the script: it listens to the script's log lines to show what it is
doing now, marks the run Failed when the script logs a critical error, and keeps the
paths of the four CSVs with the run (`data/job_results/atom_nokia_recon/<run time>/summary.json`)
so Order Repush can show them per run (counts, then one tab per CSV with a download).
cx_Oracle and the Oracle client must be installed on the server (`requirements.txt`).
Every start is written to the audit log with the range.

Permissions: `nokia_jobs_v2` (repush: start / cancel a repush and download its results;
Admin only by default), `nokia_jobs` (Backup: jobs, results, history), `nokia_live` (live) and the new Overview
sub-tab `overview.programs` are on Users & roles like every other page.

## Look and feel: theme packs (white label)

All styling lives in theme files. Python code holds no colours, brand names or logos,
so a white-label build swaps files and does not change code.

```
themes/
  base.css               structural CSS for every brand (header, cards, pills, highlights, footer)
  airtel/                the default brand
    theme.yaml           product name, footer text, logo paths, font, colours, status colours, chart colours, radius
    theme.css            optional brand-only overrides (loaded after base.css)
    assets/logo.png      sidebar logo; assets/logo-icon.png when the sidebar is collapsed
  neutral/               an unbranded example (blue), useful as a starting point
```

`theme.yaml` values become CSS variables (`colors.primary` → `--color-primary`,
`status.failed_bg` → `--status-failed-bg`, `radius.card` → `--radius-card`), and
`base.css` uses only those variables. Charts take their colours from the same file.

To create a new brand:

1. Copy `themes/airtel` to `themes/<brand>`.
2. Edit `theme.yaml`: brand strings, logo paths, font and the colour tokens.
3. Replace the logos in `assets/`. Put any brand-only CSS in `theme.css`.
4. Set `THEME=<brand>` in `.env` (or `app.theme` in `config/ui_config.yaml`) and restart.
5. Set `primaryColor` in `.streamlit/config.toml` to the same value as `colors.primary`
   (Streamlit's own widgets such as radio buttons and checkboxes read it from there).

The sign-in screen text (headline, the three points, help line) is under `login:` in
`theme.yaml`.

If a required token is missing, startup stops with a clear message naming it.
`python -m pytest tests/test_theme.py` checks every bundled theme.

## System Highlights

The **System Highlights** button in the header (every page) shows a count and opens a
page that lists only:

* reports that **failed to fetch**, each with its own **Refetch** button, plus a
  **Refetch failed reports** button that queries only those reports again (the
  other reports keep their results); and
* published reports that are **Not correct**, with the conditions that failed and
  the graph that broke a condition outlined in red.

Correct reports and reports with no conditions yet are not listed.

Conditions live in `src/report_rules.py`. Every report ships with **empty**
condition lists, so nothing is flagged until you add a rule. A condition is a
function that returns `True` when the report is correct:

```python
"task_performance": ReportRules(
    graphs={},
    report_conditions=[
        Condition("Has rows", lambda ctx: len(ctx.data) > 0, "Report must not be empty"),
    ],
),
```

`ctx` gives you `data` (raw rows), `standardized`, `summary` (per-node view for
summary reports) and `window`. A condition that raises an error shows as
**Check error** and is highlighted, without breaking the page.

## Nokia ticket reports (RITM export)

Two reports under the four tables on **Nokia Dashboards**, built from the raw RITM
ticket export that arrives by email (`config/ticket_reports.yaml`, code in
`src/ticket_reports.py`).

**Daily step (for now):** save the email attachment in `data/` (e.g.
`data/RITM Report_25_nov.xlsx`). The newest file whose name starts with `RITM` is
used (.xlsx, .xls or .csv). The Outlook reader in `config/email_rules.yaml` can be
set up later to save it there automatically.

Three columns are added, exactly like the Excel sheet:

| Column | Excel | Here |
|---|---|---|
| Ageing Minute | `=(D2-C2)*1440` | `Resolved Date Time` − `Opened`, in minutes |
| Ageing_Range | `=IF(T2>480,">8Hr",IF(T2>240,">4 Hr",...,IF(T2>=0,"0 - 15 Min")))` | `ageing_ranges` in the config; blank or negative = "No ageing" |
| Resolver Category | `=MID(K2,SEARCH("))",K2)+2,SEARCH(".",K2)-SEARCH("))",K2)-1)` | text of `Necessary Comments(Customer Visible)` after `))` up to and including the first `.`; blank or error = **Automation** |

1. **Nokia Ticket Ageing <D-1>**: tickets *opened* on D-1, Ageing_Range rows (ascending)
   × Resolver Group columns (Automation, Manual; an empty Resolver Group counts as Manual,
   `blank_group_as` in the config),
   Grand Total row and column, and **Automation % = Automation tickets / all tickets × 100**
   (Resolver Group = Automation). An expander shows the ticket rows with the three added columns.
2. **Nokia Category Wise Tickets**: tickets per Resolver Category. Each time the export
   loads, D-1's counts are saved to `data/ticket_history/<YYYY-MM-DD>.csv` (category, count)
   and kept for good (`history_keep_days: 0`), so the history builds up over the years.
   A filter on the page picks **Week** (Mon–Sun) or **Month** (one column per day) or
   **Year** (one column per month), and a date picks which week, month or year.
   Back up `data/ticket_history/` with the rest of `data/`.
   The files for 17–24 Nov 2026 were filled in from the reference screenshot.

If the export has no ticket opened on D-1 (e.g. the file was not replaced), the latest day
in the file is shown and the page says so. If a header changes, edit `columns:` in the
config; a missing column is named on the page with the columns the file has.

## Which report goes on which screen (`config/layout.yaml`)

Screens do not hard-code reports. `config/layout.yaml` lists, per screen, the
reports to show; each is drawn as its one table:

```yaml
screens:
  overview:
    reports:
      - report: task_performance          # report id from config/queries.yaml
      - report: task_day
      - report: task_night
      - report: nonfield_order
  report_breakdown:
    reports:
      - report: task_performance
      - report: task_day
  db_monitoring:
    reports: []
```

* **Move a report:** cut its `- report:` block and paste it under another screen.
  To show it on two screens, copy it. Click **Refresh Data**; no restart or code change.
* **Add a screen:** add a new key with a `title` (and optionally a Material icon
  name). It appears in the sidebar on the next refresh.
* **Graphs** are no longer shown. The graph code (`src/report_graphs.py`) is kept:
  adding `graphs: [...]` to a report draws those graphs under its table
  (`volume_by_node`, `failed_by_node`, `ftd_vs_mtd`, `failed_pct_ftd_vs_mtd`,
  `latency_distribution`, `status_breakdown`, `hourly_trend`).
* A typo (unknown report or graph) stops the app with a message naming the line.

## Adding another database

Add an entry under `databases:` that uses `*_env` references, then add queries with
`source: <key>`. For MySQL, `pip install PyMySQL`. For PostgreSQL,
`pip install "psycopg[binary]"`.

## Manual verification checklist (run in VS Code)

- [ ] `python --version` reports 3.12.x, and `pip install -r requirements.txt` succeeds.
- [ ] `python -m pytest -q` passes.
- [ ] `.env` exists, has the real values, and is **not** tracked by git (`git check-ignore .env`).
- [ ] The DB password from the original file has been rotated, and the account is read-only.
- [ ] `python -m src.backend.existing_logic_adapter --describe` lists the columns for all four reports. This confirms network, listener, service name, credentials and SELECT grants on `ilink.*`.
- [ ] If you see DPY-3010 (an old DB version), enable thick mode with `oracledb.init_oracle_client()` and Oracle Instant Client.
- [ ] `python -m src.backend.existing_logic_adapter` writes 4 CSVs to `data/`, and the row counts match the original script.
- [ ] Fill in `timestamp_column`, `status_column`, `count_column` and `date_filter` in `config/queries.yaml` from the real columns, plus the `status_mapping` values.
- [ ] `streamlit run app.py`. The sources move from **Not Verified** to **Healthy**, and the execution times look reasonable compared with `query_timeout_seconds`.
- [ ] With the today-filter on, Total Records Today matches a manual `COUNT(*)` for today in SQL Developer.
- [ ] DB mode: the first load of the day writes `data/<report>.csv` and `data/.refresh/<report>.json`. Later loads, Refresh Data and Force refresh do not query the DB (the log shows no "querying the database" line) until the next window. **Fetch reports from database** queries again and overwrites the CSVs.
- [ ] Stop the DB listener and open the dashboard in the next window: the reports show the last CSV marked stale and are listed under System Highlights; after the listener is back, Refetch loads them.
- [ ] Set a wrong password in `.env`: that source shows **Failed** with a sanitized message, the other sources still load, and `logs/dashboard.log` has the details without the password.
- [ ] The header shows **System Highlights** on every page. Stop one database (or point a query at a missing table): its count goes up, the report appears under **Failed to fetch**, and **Refetch** reloads only that report.
- [ ] Add one condition in `src/report_rules.py` that is false: the report appears under **Not correct** with that condition and graph marked.
- [ ] Move `task_performance` from `overview` to `db_monitoring` in `config/layout.yaml` and click Refresh Data: its panel moves with no code change. Put it back afterwards.
- [ ] `THEME=neutral streamlit run app.py` shows the unbranded theme with no code changes.
- [ ] `streamlit run app.py` opens the **Sign in** screen, not the dashboard. Sign in as `admin` / `Start#Dash2026`, set your own password, and you land on the Overview.
- [ ] As Admin, add one user per role. Each one is forced to set a password at first sign-in and then sees the pages and sub-tabs their role allows (L1: everything, view only).
- [ ] Add a user as L2, untick Report Breakdown > Node details, save: the Users list shows "Custom · 1 change"; signed in as that person, Node details is gone. On Roles & responsibilities, tick Action for L1 on one sub-tab and Save defaults: L1 users get it on their next click, and the audit log shows the change.
- [ ] Five wrong passwords lock the account; **Unlock** on Users & roles releases it. The audit log shows each step.
- [ ] With `USER_STORE_MODE=db` and the `USERS_DB_*` values set, the same steps work and the users appear in `DOD_USERS`.
- [ ] Check that `logs/dashboard.log` contains no passwords, tokens or full connection strings.

## Screen behaviour

* The page files live in `views/` (renamed from `pages/` so Streamlit does not add
  its own page menu).
* At launch, and after signing in, only a loading icon shows until the page has
  fully loaded.
* The red top bar stays fixed while you scroll; the title, date and time, System
  Highlights and the user menu sit on one line.
* When the side panel is collapsed, the small Airtel logo opens it again
  (`logo_icon` in the theme).
