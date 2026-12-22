import json

from secdata.coverage import m07_enforcement_risk as m07

LISTING = (
    '<html><body><table>'
    "<tr><td><a href='/enforcement-litigation/litigation-releases/lr-5'>"
    "In re Acme Corp</a></td>"
    '<td><time datetime="2026-01-15">Jan 15</time></td></tr>'
    "<tr><td><a href='/enforcement-litigation/litigation-releases/lr-4?x=1'>"
    "In re Beta Inc</a></td>"
    '<td><time datetime="2026-01-10">Jan 10</time></td></tr>'
    "</table>"
    '<a href="/enforcement-litigation/litigation-releases?page=1">next</a>'
    "</body></html>"
)
DETAIL5 = ("<html><body><article>"
           "<h1>SEC Charges Acme Corp</h1>"
           "<p>The SEC today charged Acme Corp with fraud. "
           "Settlement requires no admission.</p>"
           "</article></body></html>")


class FakeClient:
    def __init__(self, routes):
        self.routes = routes

    def _match(self, url):
        for key, val in self.routes.items():
            if key in url:
                return val
        raise AssertionError("unrouted URL: " + url)

    def get_json(self, url, **kw):
        return self._match(url)

    def get_text(self, url, **kw):
        return self._match(url)

    def get_bytes(self, url, **kw):
        val = self._match(url)
        return val if isinstance(val, bytes) else val.encode("utf-8")


def test_run_end_to_end(tmp_path):
    client = FakeClient({
        "litigation-releases?page=": LISTING,  # page=0 probe + page=1
        "/lr-5": DETAIL5,
        "/lr-4": DETAIL5,
    })
    out = tmp_path / "out"
    rc = m07.run(client, out, max_details=10)
    assert rc == 0
    rows = [json.loads(l) for l in
            (out / "releases.jsonl").read_text().splitlines() if l.strip()]
    by_id = {r["source_id"]: r for r in rows}
    assert set(by_id) == {"LR-5", "LR-4"}
    r5 = by_id["LR-5"]
    assert r5["title"] == "In re Acme Corp"
    assert r5["action_date"] == "2026-01-15"
    assert r5["has_detail"] == 1
    assert "charged Acme Corp" in r5["description"]
    assert (out / "docs" / "LR-5.txt").exists()
    # re-run: cursor wraps, dedupe keeps one row per release, docs reused
    rc2 = m07.run(client, out, max_details=10)
    assert rc2 == 0
    rows2 = [json.loads(l) for l in
             (out / "releases.jsonl").read_text().splitlines() if l.strip()]
    assert len(rows2) == 2
