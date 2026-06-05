import tech_profile
import watch_subscriptions
from _p23_test_helpers import install_storage, profile_with_dep


def test_private_scope_is_not_implicitly_consented(monkeypatch):
    install_storage(monkeypatch)
    watch_subscriptions.clear_for_tests()
    monkeypatch.setattr(
        tech_profile, "read_profile",
        lambda uid: profile_with_dep("@company/private", "1.0.0"))
    preview = watch_subscriptions.preview("alice")
    assert preview["queries"][0]["likely_private"] is True
    entry = watch_subscriptions.consume_preview("alice", preview["preview_token"])
    watch_subscriptions.write_opt_in(
        "alice", fingerprint=entry["identity_fingerprint"], private_opt_ins=[])
    assert watch_subscriptions.read("alice")["consented_private_deps"] == []
