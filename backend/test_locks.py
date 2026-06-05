import watch_loop


def test_striped_lock_is_stable_and_bounded():
    assert watch_loop.user_lock("alice") is watch_loop.user_lock("alice")
    assert len(watch_loop._STRIPED_LOCKS) == 64
