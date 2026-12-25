# The dashboard

The dashboard is a page in your web browser for trying scenarios and rules without writing a file.
It runs on your own computer: `handoverlab gui` starts a small local server and opens the page.
No account, server or domain is needed and nothing is sent anywhere.

```bash
python -m pip install -e ".[gui]"          # Streamlit and matplotlib; the core package needs neither
handoverlab gui                            # opens http://127.0.0.1:8501, or the next free port
handoverlab gui --port 8600 --headless     # another port, no browser window (open the address yourself)
```

The command prints the address to open (`Dashboard: http://127.0.0.1:8501`). Stop it with Ctrl+C in the terminal.

Without `--port` the dashboard uses port 8501; if that port cannot be opened it takes a free one and says so.
A port named with `--port` is used as it is or refused with the reason, never replaced. `--address` sets the address to
listen on; the default 127.0.0.1 can be reached from your own computer only. Options of Streamlit, all with a dot in
the name, are passed on (`handoverlab gui --server.maxUploadSize 500`); `streamlit run --help` lists them.

![Dashboard: map of the users coloured by serving cell](../images/dashboard.png)

## Choosing what to run

**Scenario (left).** Street grid (the TR 37.885 urban grid with buildings) or open area (the same
rectangle with a hexagonal site grid, no buildings); blocks per side; site spacing; carrier
frequency; the TR 38.901 path-loss model; the number of users, their speed profile and their
traffic (constant rates, full buffer, periodic packets or FTP model 3); the run length and the
warm-up (not counted in the metrics); the number of seeds (three by default, so that the
comparison has confidence intervals) and the first seed.

**Handover rules.** One to four rules, each Event A3 (offset and time-to-trigger) or conditional
handover (preparation and execution offsets, execution time-to-trigger, prepared cells). Every rule
runs on the same worlds and radio samples, so the comparison is paired.

**Run** shows a progress bar per seed. The default settings run in about ten seconds.

## Results

- **Map.** The users of the first seed on the layout at the chosen time, coloured by their serving
  cell, with a line to the serving site; grey users are executing a handover or re-establishing
  after a failure. Choose the rule, move the time slider or press *Play*. The table next to the
  map counts the handovers, failures and re-establishments up to that time.
- **Where.** The paths of the users of the first seed with a mark at every handover, unnecessary
  handover and failure: where on the map the rule hands over too often or fails.

  ![Dashboard: where handovers happen](../images/dashboard-where.png)

- **Compare.** Every rule against the first one on the same worlds: the mean of each metric with
  its 95 % confidence interval over the seeds, and the paired difference with its interval
  (`significant` when the interval excludes zero). These are the statistics of the study report.

  ![Dashboard: comparison with confidence intervals](../images/dashboard-compare.png)

- **Charts.** Handovers, unnecessary handovers, failures and delivered rate per rule (mean over
  the seeds, with their range), failures by cause, and the cumulative handovers and failures over
  time.
- **Table.** The mean of the main metrics per rule.
- **Study.** The status of a study folder written by `handoverlab study`, the same lines that
  `handoverlab status` prints, also while the study is running in another terminal.
- **Downloads.** Metrics (CSV, one row per seed and rule, as `handoverlab run` writes them),
  results (JSON with the settings, the resolved scenario and the fingerprints), event logs (CSV),
  traces of the first seed (CSV), the comparison with its intervals (CSV), the figures (PNG), and an experiment file (YAML) that repeats
  the run exactly with `handoverlab run dashboard.yaml`.

![Dashboard: charts](../images/dashboard-charts.png)

## Behind the page

All logic is in `handoverlab.gui.logic` and works without Streamlit: `Settings` and
`RuleSettings` hold the choices, `run()` runs them (with the event-log level `full` on the first
seed, so the serving cell of every user is known at every time), and `map_figure()`,
`metrics_figure()`, `causes_figure()`, `timeline_figure()`, `events_map_figure()`,
`comparison_figure()`, `comparison_rows()`, `study_status_lines()` and the download functions make the
outputs (`python tools/make_readme_images.py` rebuilds the pictures of this page). Use them in a notebook:

```python
from handoverlab.gui import logic

s = logic.Settings(layout="open_area", users=30, profile="veh30", duration_s=60, seeds=3)
out = logic.run(s, [logic.RuleSettings("a3", "A3"), logic.RuleSettings("cho", "CHO")])
logic.map_figure(out, rule=1, frame=40).savefig("map.png")
```

For studies (tuning, gates, paired tests) use the command line; the dashboard is for exploring.

## If the dashboard does not start

These problems are seen mostly on Windows.

- **`port N is in use by another program`.** Leave `--port` out, or name another port. On Windows
  `netstat -ano | findstr :8501` shows the number of the process that holds port 8501.
- **`port N is reserved by Windows (WinError 10013)`.** Windows keeps ranges of ports for Hyper-V, WSL and Docker. No
  program is using the port, but Windows does not hand it out. The ranges can change after a restart; this command lists
  them:

  ```powershell
  netsh interface ipv4 show excludedportrange protocol=tcp
  ```

  Leave `--port` out, or name a port outside the listed ranges.
- **Port 3000.** It is refused: Streamlit keeps this port for its development mode. With Streamlit 1.40 or older the
  page then connects to port 8501 instead of its own server and shows `Connection failed`.
- **The page opens but stays at "Connecting" or shows "Connection failed".** Open exactly the address that the command
  printed, and check that the command is still running in its terminal. The old address `localhost` can lead to another
  program on some computers; the dashboard therefore uses 127.0.0.1.
- **`Port N is not available` from version 2.13.0 or older.** This message of Streamlit hides which of the two causes
  above applies. Update: `python -m pip install --upgrade "handoverlab[gui]"`.

The switches `--server.enableCORS false` and `--server.enableXsrfProtection false` are not needed for any of these:
Streamlit always accepts a page opened from 127.0.0.1 or localhost. They let any web page in the browser talk to the
dashboard, so leave them alone.
