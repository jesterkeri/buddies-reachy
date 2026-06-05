from watch_sources import osv


class Response:
    status_code = 200
    content = b'{"results":[{"vulns":[{"id":"GHSA-test","modified":"2026-01-01Z"}]}]}'

    def raise_for_status(self):
        pass

    def json(self):
        return {"results": [{"vulns": [{"id": "GHSA-test", "modified": "2026-01-01Z"}]}]}


class DetailResponse(Response):
    content = b'{"id":"GHSA-test","summary":"real","affected":[]}'

    def json(self):
        return {"id": "GHSA-test", "summary": "real", "affected": []}


class Client:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def post(self, *args, **kwargs):
        return Response()

    def get(self, *args, **kwargs):
        return DetailResponse()


def test_querybatch_is_aligned(monkeypatch):
    monkeypatch.setattr(osv.httpx, "Client", Client)
    rows = osv.query_batch([{
        "ecosystem": "npm", "name": "next", "version": "15.0.0",
        "identity": "npm:next", "repo_full_names": ["owner/repo"],
    }])
    assert rows[0]["status"] == "SUCCESS"
    assert rows[0]["vulns"][0]["id"] == "GHSA-test"
