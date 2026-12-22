"""Offline tests for secdata.newlistings (SEC 8-A12B new listings)."""
import json
import sys
from argparse import Namespace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from secdata import newlistings  # noqa: E402


def _payload(*sources):
    return {"hits": {"hits": [{"_source": s} for s in sources]}}


def test_parse_hits_basic():
    payload = _payload(
        {"display_names": ["Acme NewCo Inc. (ANW)", "ACME NEWCO"],
         "cik": "0001234567", "file_date": "2026-12-01"},
        {"display_names": ["Globex Trust Series 1 (GST1)"], "cik": "2",
         "file_date": "2026-12-02"},
        {"display_names": ["Alphabet Inc. (GOOGL)"], "cik": "3",
         "file_date": "2026-12-03"},
        {"display_names": ["No Parentheses Co"], "cik": "4",
         "file_date": "2026-12-04"},
        {"display_names": ["Acme NewCo Inc. (ANW)"], "cik": "9",
         "file_date": "2026-12-05"},
        {"cik": "5", "file_date": "2026-12-06"},
    )
    events = newlistings.parse_hits(payload)
    assert len(events) == 1
    e = events[0]
    assert e["ticker"] == "ANW" and e["event_type"] == "ipo"
    assert e["company_name"] == "Acme NewCo Inc."
    assert e["event_name"] == "ANW Listed (SEC 8-A12B)"
    assert e["event_date"] == "2026-12-01"
    assert e["source_url"].endswith("CIK=0001234567")
    assert e["importance"] == 3 and e["source"] == "SEC"


def test_parse_hits_skip_tickers():
    payload = _payload({"display_names": ["Beta Corp (BETA)"], "cik": "7",
                        "file_date": "2026-12-01"})
    assert newlistings.parse_hits(payload, skip_tickers={"BETA"}) == []


def test_window_start():
    assert newlistings.window_start(date(2026, 12, 21)) == "2026-10-02"
    assert newlistings.window_start(date(2026, 1, 15)) == "2025-11-02"


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get_json(self, url, **kw):
        self.urls.append(url)
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def _args(**kw):
    base = dict(days=None, size=100, dry_run=False)
    base.update(kw)
    return Namespace(**base)


def test_run_writes_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(newlistings.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    payload = _payload({"display_names": ["Acme NewCo Inc. (ANW)"],
                        "cik": "1234567", "file_date": "2026-12-01"})
    client = FakeClient(payload)
    monkeypatch.setattr(newlistings, "default_client", lambda: client)
    assert newlistings.run(_args()) == 0
    url = client.urls[0]
    assert "search-index" in url and "forms=8-A12B" in url
    rows = [json.loads(l) for l in
            (tmp_path / "newlistings.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["ticker"] == "ANW"


def test_run_days_override_and_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(newlistings.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    payload = _payload({"display_names": ["Acme NewCo Inc. (ANW)"],
                        "cik": "1", "file_date": "2026-12-01"})
    client = FakeClient(payload)
    monkeypatch.setattr(newlistings, "default_client", lambda: client)
    assert newlistings.run(_args(days=30, dry_run=True)) == 0
    assert "startdt=" in client.urls[0]
    assert not (tmp_path / "newlistings.jsonl").exists()


def test_run_fetch_failure_returns_1(tmp_path, monkeypatch):
    monkeypatch.setattr(newlistings.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    monkeypatch.setattr(newlistings, "default_client",
                        lambda: FakeClient(RuntimeError("boom")))
    assert newlistings.run(_args()) == 1
