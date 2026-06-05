import scan_status


def test_scan_lifecycle_and_sources():
    scan_status.clear_for_tests()
    scan_status.create("s1", "alice")
    scan_status.update("s1", status="running", started=True)
    done = scan_status.update("s1", status="completed", summary={"alerts": 2}, finished=True)
    assert done["started_at_ms"] and done["finished_at_ms"]
    assert scan_status.latest_for_user("alice")["status"] == "completed"
    scan_status.set_source("osv", available=False, error="down")
    assert scan_status.sources()["osv"]["last_error"] == "down"
    for index in range(12):
        scan_status.create(f"ring-{index}", "bob")
    assert scan_status.get("ring-0") is None
    assert scan_status.get("ring-11") is not None
