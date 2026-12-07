"""Report checks, refetch and the System Highlights page."""
from datetime import datetime

import pandas as pd
import pytest

import src.backend_data_provider as bdp
from src.backend_data_provider import BackendDataProvider
from src.config import load_config
from src.data_provider import build_time_window
from src.models import CheckStatus, ConnectionStatus as CS, QueryResult
from src.report_checks import CheckContext, Condition, ReportRules, run_checks

WINDOW = build_time_window("Asia/Kolkata", datetime(2026, 11, 20, 10, 0))


def _ok(qid="r1"):
    return QueryResult(query_id=qid, display_name=qid, source_name="s", source_type="oracle",
                       category="c", status=CS.HEALTHY, attempted_at=WINDOW.now,
                       succeeded_at=WINDOW.now, data=pd.DataFrame({"A": [1, 2]}), row_count=2)


def _ctx(res):
    return CheckContext(res.query_id, res.data, pd.DataFrame(), None, WINDOW)


def _check(rules, res=None):
    res = res or _ok()
    return run_checks(res, rules, _ctx(res))


def test_no_conditions_is_not_assumed_correct():
    c = _check(ReportRules(graphs={"g": "Graph"}))
    assert c.status == CheckStatus.NO_CONDITIONS and not c.needs_attention


def test_all_conditions_met_is_correct():
    c = _check(ReportRules(report_conditions=[Condition("rows", lambda x: len(x.data) == 2)]))
    assert c.status == CheckStatus.CORRECT and not c.needs_attention


def test_graph_condition_not_met_marks_report_and_graph():
    rules = ReportRules(graphs={"g1": "One", "g2": "Two"},
                        graph_conditions={"g1": [Condition("fail", lambda x: False)],
                                          "g2": [Condition("pass", lambda x: True)]})
    c = _check(rules)
    assert c.status == CheckStatus.NOT_CORRECT and c.needs_attention
    assert [g.graph_id for g in c.failing_graphs] == ["g1"]


def test_condition_error_is_caught_and_highlighted():
    c = _check(ReportRules(report_conditions=[Condition("boom", lambda x: 1 / 0)]))
    assert c.status == CheckStatus.CHECK_ERROR and c.needs_attention
    assert c.conditions[0].passed is None and c.conditions[0].error


def test_unpublished_report_is_not_checked():
    res = _ok()
    res.status, res.succeeded_at = CS.FAILED, None
    called = []
    c = _check(ReportRules(report_conditions=[Condition("x", lambda x: called.append(1))]), res)
    assert c.status == CheckStatus.NOT_PUBLISHED and not called


class _FlakyQS:
    """task_night fails on the first call and succeeds after that."""

    def __init__(self, cfg):
        self.cfg, self.calls = cfg, {}

    def run(self, qid, w):
        n = self.calls[qid] = self.calls.get(qid, 0) + 1
        q = self.cfg.queries[qid]
        r = QueryResult(query_id=qid, display_name=q.display_name, source_name=q.source,
                        source_type="oracle", category=q.category, status=CS.HEALTHY,
                        attempted_at=w.now, succeeded_at=w.now,
                        data=pd.DataFrame({"A": [n]}), row_count=1)
        if qid == "task_night" and n == 1:
            r.status, r.succeeded_at, r.data, r.error_summary = (CS.FAILED, None,
                                                                 pd.DataFrame(), "ORA-00942: x")
        return r


@pytest.fixture()
def provider():
    cfg = load_config(env_file="/nonexistent.env")
    qs = _FlakyQS(cfg)
    return BackendDataProvider(cfg, query_service=qs), qs


def test_refetch_only_failed_and_keeps_others(provider):
    p, qs = provider
    data = p.load_dashboard_data(WINDOW)
    assert [r.query_id for r in data.fetch_failed()] == ["task_night"]
    assert data.highlight_count() == 1
    others = {q: r.data.iloc[0, 0] for q, r in data.query_results.items() if q != "task_night"}

    data2 = p.refetch_queries(data, ["task_night"])
    assert data2.fetch_failed() == [] and data2.highlight_count() == 0
    assert qs.calls["task_night"] == 2
    assert all(qs.calls[q] == 1 for q in others)              # others were not re-queried
    assert {q: data2.query_results[q].data.iloc[0, 0] for q in others} == others


def test_rules_from_report_rules_flow_into_dashboard(provider, monkeypatch):
    p, _ = provider
    monkeypatch.setitem(bdp.REPORT_RULES, "task_day",
                        ReportRules(report_conditions=[Condition("never", lambda x: False)]))
    data = p.load_dashboard_data(WINDOW)
    assert [c.query_id for c in data.not_correct()] == ["task_day"]
    assert data.highlight_count() == 2      # task_night failed + task_day not correct


def test_shipped_rules_are_empty_placeholders():
    from src.report_rules import REPORT_RULES
    for rules in REPORT_RULES.values():
        assert rules.report_conditions == []
        assert all(conds == [] for conds in rules.graph_conditions.values())
