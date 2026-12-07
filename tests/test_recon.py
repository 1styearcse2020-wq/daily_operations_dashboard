"""The team's repush script (scripts/atom_nokia_repush.py) run from the dashboard, with a
fake cx_Oracle and a fake FlowOne. The script itself is not changed by the app."""
import importlib
import json
import sys
import types
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

from tests.conftest import ROOT

F, T = "17-NOV-26 01:00:00 PM", "17-NOV-26 02:00:00 PM"


class FakeCursor:
    def __init__(self, db):
        self.db, self.rows, self.description = db, [], None

    def execute(self, sql, binds=None, **kw):
        binds = {**(binds or {}), **kw}
        self.db.calls.append((" ".join(sql.split()), binds))
        if "SELECT DISTINCT ORDR_NMBR" in sql:
            self.description = [("ORDR_NMBR",)]
            self.rows = [(o,) for o in self.db.atom_orders]
        elif "SELECT BASE_ORDER" in sql:
            self.rows = [(v,) for v in binds.values() if v in self.db.nokia_orders]
        elif "PROV_RQST" in sql:
            p = self.db.payloads.get(binds["order_id"])
            self.rows = [] if p is None else [(binds["order_id"], p)]

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class FakeDB:
    def __init__(self, atom_orders=(), nokia_orders=(), payloads=None, fail=False):
        self.atom_orders, self.nokia_orders = list(atom_orders), set(nokia_orders)
        self.payloads, self.calls, self.dsns, self.fail = payloads or {}, [], [], fail

    def connect(self, *, user, password, dsn):
        if self.fail:
            raise RuntimeError("ORA-12541: TNS:no listener")
        self.dsns.append({"user": user, "password": password, "dsn": dsn})
        db = self

        class Conn:
            def cursor(self):
                return FakeCursor(db)

            def close(self):
                pass
        return Conn()


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, json.dumps(body or {})
        self.ok = status < 400

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            import requests
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")


class FakeFlowOne:
    def __init__(self, push_statuses=(200,)):
        self.pushes, self.auth_requests, self.tokens, self.statuses = [], [], 0, list(push_statuses)

    def __call__(self, url, **kw):
        if url.endswith("/oauth/token"):
            self.auth_requests.append((kw["headers"], kw["files"]))
            self.tokens += 1
            return Resp(200, {"access_token": f"t{self.tokens}"})
        self.pushes.append((kw["headers"]["Authorization"], kw["json"]))
        return Resp(self.statuses.pop(0) if self.statuses else 200, {"id": "ok"})


@pytest.fixture()
def script(tmp_path, monkeypatch):
    """The script with a fake cx_Oracle and FlowOne; its folders point to tmp_path."""
    db, api = FakeDB(), FakeFlowOne()
    monkeypatch.setenv("REPUSH_ATOM_DB_USERNAME", "atom-user-test")
    monkeypatch.setenv("REPUSH_ATOM_DB_PASSWORD", "atom-password-test")
    monkeypatch.setenv("REPUSH_ATOM_DB_DSN", "atom-host:1535/ATOM")
    monkeypatch.setenv("REPUSH_NOKIA_DB_USERNAME", "nokia-user-test")
    monkeypatch.setenv("REPUSH_NOKIA_DB_PASSWORD", "nokia-password-test")
    monkeypatch.setenv("REPUSH_NOKIA_DB_DSN", "nokia-host:1535/NOKIA")
    monkeypatch.setenv("REPUSH_FLOWONE_URL", "https://flowone.test/serviceorder")
    monkeypatch.setenv("REPUSH_FLOWONE_AUTH_URL", "https://flowone.test/oauth/token")
    monkeypatch.setenv("REPUSH_FLOWONE_BASIC_AUTH", "Basic test-header")
    monkeypatch.setenv("REPUSH_FLOWONE_USERNAME", "flow-user-test")
    monkeypatch.setenv("REPUSH_FLOWONE_PASSWORD", "flow-password-test")
    monkeypatch.setenv("REPUSH_DRY_RUN", "false")
    monkeypatch.setitem(sys.modules, "cx_Oracle",
                        types.SimpleNamespace(connect=lambda **kw: db.connect(**kw)))
    sys.modules.pop("scripts.atom_nokia_repush", None)
    mod = importlib.import_module("scripts.atom_nokia_repush")
    monkeypatch.setattr(mod, "REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(mod.requests, "post", api)
    mod._FLOWONE_ACTIVE_TOKEN = None
    yield types.SimpleNamespace(mod=mod, db=db, api=api, reports=tmp_path / "reports")
    sys.modules.pop("scripts.atom_nokia_repush", None)


def test_script_is_the_original_with_folders_inside_the_app():
    src = (ROOT / "scripts" / "atom_nokia_repush.py").read_text(encoding="utf-8")
    assert "import cx_Oracle" in src and '_env_bool("REPUSH_DRY_RUN", False)' in src
    assert "chunk_size = 900" in src and "def create_csv_reports(" in src
    for key in ("REPUSH_ATOM_DB_USERNAME", "REPUSH_ATOM_DB_PASSWORD", "REPUSH_ATOM_DB_DSN",
                "REPUSH_NOKIA_DB_USERNAME", "REPUSH_NOKIA_DB_PASSWORD", "REPUSH_NOKIA_DB_DSN",
                "REPUSH_FLOWONE_URL", "REPUSH_FLOWONE_AUTH_URL", "REPUSH_FLOWONE_BASIC_AUTH",
                "REPUSH_FLOWONE_USERNAME", "REPUSH_FLOWONE_PASSWORD"):
        assert key in src
    assert "atom_hb.txt" not in src and "nokia.txt" not in src
    assert 'REPORT_DIR = os.path.join(APP_DIR, "reports", "repush")' in src
    assert (ROOT / "reports" / "repush" / "README.md").is_file()
    ignore = (ROOT / ".gitignore").read_text()
    assert ".env" in ignore and "reports/repush/*.csv" in ignore


def test_folders_resolve_inside_the_app(script):
    import importlib as il
    fresh = il.reload(script.mod)                # module values, not the test's monkeypatch
    assert Path(fresh.REPORT_DIR) == ROOT / "reports" / "repush"
    assert not hasattr(fresh, "PASS_DIR")


def test_full_run_with_from_and_to_from_the_page(script):
    from src.repush_job import run_repush, summary_text
    payload = {"order": {"id": "A3"}}
    script.db.__init__(["A1", "A2", "A3", "A4"], nokia_orders={"A1", "A2"},
                       payloads={"A3": '"' + json.dumps(payload).replace('"', '""') + '"'})
    steps = []
    s = run_repush(F, T, steps.append)
    assert (s["total_atom"], s["found_in_nokia"], s["missing"], s["repushed"]) == (4, 2, 2, 1)
    assert s["breakdown"] == {"SUCCESS": 1, "SKIPPED_MISSING_DATA": 1} and s["mode"] == "LIVE PUSH"
    assert script.api.pushes == [("Bearer t1", payload)]               # exact JSON, unchanged
    assert script.db.calls[0][1] == {"start_dt": F, "end_dt": T}       # From / To from the page
    assert script.db.dsns[0] == {
        "user": "atom-user-test", "password": "atom-password-test",
        "dsn": "atom-host:1535/ATOM",
    }
    assert {
        "user": "nokia-user-test", "password": "nokia-password-test",
        "dsn": "nokia-host:1535/NOKIA",
    } in script.db.dsns
    headers, files = script.api.auth_requests[0]
    assert headers["Authorization"] == "Basic test-header"
    assert files["username"] == (None, "flow-user-test")
    assert files["password"] == (None, "flow-password-test")
    assert sorted(Path(p).parent for p in s["files"].values())[0] == script.reports
    names = sorted(Path(p).name.rsplit("_", 2)[0] for p in s["files"].values())
    assert names == ["atom_orders", "missing_orders", "repush_full_audit", "repush_success_orders"]
    assert pd.read_csv(s["files"]["missing"])["ORDR_NMBR"].tolist() == ["A3", "A4"]
    assert steps[0] == "Fetching Nokia-bound orders from Atom"
    assert "Checking orders in Nokia: batch 1 of 1" in steps
    assert "Repushing missing orders: 2 of 2 (A4)" in steps
    assert "LIVE PUSH: 4 Atom orders, 2 missing in Nokia, 1 repushed" in summary_text(s)


def test_missing_oracle_env_is_reported_without_fallback(script, monkeypatch):
    monkeypatch.delenv("REPUSH_ATOM_DB_PASSWORD")
    with pytest.raises(RuntimeError, match="REPUSH_ATOM_DB_PASSWORD is not set"):
        script.mod.atom_connections()


def test_no_orders_in_range(script):
    from src.repush_job import run_repush, summary_text
    s = run_repush(F, T)
    assert s["files"] == {} and s["total_atom"] == 0
    assert "No orders found" in summary_text(s)


def test_critical_error_fails_the_run(script):
    from src.repush_job import RepushFailed, run_repush
    script.db.fail = True
    with pytest.raises(RepushFailed, match="TNS:no listener"):
        run_repush(F, T)


def test_validation_is_the_scripts():
    from src.repush_job import to_oracle_time, validate_range
    t = datetime(2026, 11, 17, 13, 0)
    assert to_oracle_time(t) == F
    assert validate_range(t, t) == []
    assert "cannot be earlier than Start" in validate_range(t, datetime(2026, 11, 17, 12))[0]


def test_job_records_the_scripts_results(script, tmp_path, monkeypatch):
    from src.config import load_config
    from src.job_runner import run_job
    from src.jobs import load_jobs_config, results_dir
    monkeypatch.setenv("CSV_DATA_FOLDER", str(tmp_path / "data"))
    script.db.__init__(["A1", "A2"], nokia_orders={"A1"}, payloads={"A2": '{"x": 2}'})
    cfg, jobs = load_config(env_file="/nonexistent.env"), load_jobs_config()
    job = jobs.job("atom_nokia_recon")
    assert "From and To are required" in run_job(cfg, jobs, job, "test")["MESSAGE"]
    row = run_job(cfg, jobs, job, "Run now by x", {"from": F, "to": T}, by="x")
    assert row["STATUS"] == "SUCCESS" and "1 missing in Nokia" in row["MESSAGE"]
    runs = sorted(results_dir(cfg, jobs.record, "atom_nokia_recon").iterdir())
    summ = json.loads((runs[-1] / "summary.json").read_text())
    assert summ["repushed"] == 1 and Path(summ["files"]["audit"]).is_file()
    script.db.fail = True
    row = run_job(cfg, jobs, job, "Run now by x", {"from": F, "to": T}, by="x")
    assert row["STATUS"] == "FAILED" and "TNS:no listener" in row["MESSAGE"]


# ------------------------------------------------------------------ page
pytest.importorskip("streamlit")
from tests.test_ui_smoke import csv_provider  # noqa: E402,F401  (fixture)


def save_run(script, start, by="ravi"):
    """A finished repush as the job leaves it: the script's CSVs and summary.json."""
    from src.dashboard_cache import get_config
    from src.jobs import load_jobs_config, results_dir
    from src.repush_job import run_repush
    script.db.__init__(["A1", "A2"], nokia_orders={"A1"}, payloads={"A2": '{"x": 2}'})
    summ = run_repush(F, T)
    folder = results_dir(get_config(), load_jobs_config().record, "atom_nokia_recon", start)
    folder.mkdir(parents=True)
    (folder / "summary.json").write_text(json.dumps(summ))
    (folder / "request.json").write_text(json.dumps({"by": by, "params": {"from": F, "to": T}}))
    return summ


def test_run_now_asks_for_from_and_to_and_validates(csv_provider, tmp_path):
    from datetime import time as dtime
    from tests.test_jobs import _app
    at = _app("views/10_Nokia_Jobs.py")
    at.selectbox(key="jobs-run-pick").set_value("atom_nokia_recon").run()
    assert not at.exception, at.exception
    keys = {d.key for d in at.date_input} | {t.key for t in at.time_input}
    assert {"jobs-in-from-d", "jobs-in-from-t", "jobs-in-to-d", "jobs-in-to-t"} <= keys
    assert not [c for c in at.checkbox if c.key in ("jobs-in-dry", "jobs-in-confirm")]   # script's DRY_RUN
    at.date_input(key="jobs-in-from-d").set_value(at.date_input(key="jobs-in-to-d").value).run()
    at.time_input(key="jobs-in-from-t").set_value(dtime(23, 59))
    at.time_input(key="jobs-in-to-t").set_value(dtime(0, 0)).run()
    assert any("cannot be earlier than Start" in e.value for e in at.error)
    assert at.button(key="jobs-run-now-btn").disabled
    at.time_input(key="jobs-in-from-t").set_value(dtime(0, 0))
    at.time_input(key="jobs-in-to-t").set_value(dtime(0, 30)).run()
    at.button(key="jobs-run-now-btn").click().run()
    assert not at.exception, at.exception
    req = json.loads((tmp_path / ".jobs" / "requests" / "atom_nokia_recon.json").read_text())
    assert req["params"] == {"from": req["params"]["from"], "to": req["params"]["to"]}
    assert req["params"]["from"].endswith("12:00:00 AM")


def test_job_results_tab_shows_the_csvs(csv_provider, script):
    from tests.test_jobs import _app
    save_run(script, datetime(2026, 11, 17, 14, 5))
    at = _app("views/10_Nokia_Jobs.py")
    assert not at.exception, at.exception
    html = " ".join(m.value for m in at.markdown)
    assert "Missing in Nokia" in html and "Atom orders" in html
    assert len(at.dataframe) >= 2
    assert any(b.label == "Download Missing in Nokia CSV" for b in at.get("download_button"))
