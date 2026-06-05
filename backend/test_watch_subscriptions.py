import pytest

import tech_profile
import watch_subscriptions
from _p23_test_helpers import install_storage, profile_with_dep


def test_preview_token_is_single_use_and_stale(monkeypatch):
    install_storage(monkeypatch)
    watch_subscriptions.clear_for_tests()
    monkeypatch.setattr(tech_profile, "read_profile", lambda uid: profile_with_dep())
    preview = watch_subscriptions.preview("alice")
    entry = watch_subscriptions.consume_preview("alice", preview["preview_token"])
    assert entry["queries"][0]["version"] == "15.0.0"
    with pytest.raises(watch_subscriptions.PreviewTokenInvalid):
        watch_subscriptions.consume_preview("alice", preview["preview_token"])

    preview = watch_subscriptions.preview("alice")
    monkeypatch.setattr(tech_profile, "read_profile",
                        lambda uid: profile_with_dep("react", "19.0.0"))
    with pytest.raises(watch_subscriptions.PreviewStale):
        watch_subscriptions.consume_preview("alice", preview["preview_token"])


def test_durable_opt_out_latches_on_put_failure(monkeypatch):
    fake = install_storage(monkeypatch)
    watch_subscriptions.clear_for_tests()
    empty_fp = watch_subscriptions.identity_fingerprint([])
    watch_subscriptions.write_opt_in(
        "alice", fingerprint=empty_fp, private_opt_ins=[])
    fake.fail_put = True
    with pytest.raises(watch_subscriptions.DurableOptOutFailed):
        watch_subscriptions.durable_opt_out("alice")
    assert watch_subscriptions.is_denied("alice")
    assert watch_subscriptions.read("alice")["opted_in"] is False


def test_opt_in_rechecks_profile_under_mutation_lock(monkeypatch):
    install_storage(monkeypatch)
    monkeypatch.setattr(tech_profile, "read_profile",
                        lambda uid: profile_with_dep("react", "19.0.0"))
    with pytest.raises(watch_subscriptions.PreviewStale):
        watch_subscriptions.write_opt_in(
            "alice",
            fingerprint=watch_subscriptions.identity_fingerprint(
                watch_subscriptions.profile_queries(profile_with_dep())),
            private_opt_ins=[],
        )
