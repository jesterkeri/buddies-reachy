"""#109 code-r1 MAJOR — fetch_devpost_result must not green-light a broken feed.

A 200 with hackathons: [] is a legitimately empty board (ok). A 200 whose
hackathons list is non-empty but yields zero usable listings is a format change
(NOT ok), so the background loop never lights the badge on garbage.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from tools import bounties


class _FakeResp:
    def __init__(self, payload_bytes: bytes):
        self._b = payload_bytes

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._b


def _patch_payload(monkeypatch, payload):
    body = json.dumps(payload).encode()
    monkeypatch.setattr(bounties.urllib.request, "urlopen",
                        lambda *a, **k: _FakeResp(body))


def test_empty_board_is_ok_and_empty(monkeypatch):
    _patch_payload(monkeypatch, {"hackathons": []})
    r = bounties.fetch_devpost_result()
    assert r["ok"] is True and r["items"] == []


def test_non_dict_rows_are_not_ok(monkeypatch):
    # The exact case Codex flagged.
    _patch_payload(monkeypatch, {"hackathons": ["garbage"]})
    r = bounties.fetch_devpost_result()
    assert r["ok"] is False and r["items"] == []


def test_empty_dict_rows_are_not_ok(monkeypatch):
    _patch_payload(monkeypatch, {"hackathons": [{}]})
    assert bounties.fetch_devpost_result()["ok"] is False


def test_unexpected_top_level_is_not_ok(monkeypatch):
    _patch_payload(monkeypatch, {"nope": 1})
    assert bounties.fetch_devpost_result()["ok"] is False


def test_valid_listing_is_ok(monkeypatch):
    _patch_payload(monkeypatch, {"hackathons": [
        {"title": "X", "url": "https://x", "open_state": "open"}]})
    r = bounties.fetch_devpost_result()
    assert r["ok"] is True
    assert len(r["items"]) == 1 and r["items"][0]["url"] == "https://x"


def test_partial_garbage_keeps_the_valid_rows(monkeypatch):
    _patch_payload(monkeypatch, {"hackathons": [
        {"title": "Good", "url": "https://g"}, "junk", {}]})
    r = bounties.fetch_devpost_result()
    assert r["ok"] is True and len(r["items"]) == 1


def test_network_error_is_not_ok(monkeypatch):
    def _boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(bounties.urllib.request, "urlopen", _boom)
    r = bounties.fetch_devpost_result()
    assert r["ok"] is False and "down" in r["error"]


def test_fetch_devpost_wrapper_returns_empty_list_on_broken_feed(monkeypatch):
    # Chat path contract unchanged: [] on any failure, including the new
    # garbage-feed detection.
    _patch_payload(monkeypatch, {"hackathons": ["garbage"]})
    assert bounties.fetch_devpost() == []
