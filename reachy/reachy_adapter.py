"""Detachable Reachy Mini body adapter (3F).

Maps agents to signature head/antenna poses and drives the robot (or the MuJoCo
sim) via the proven SDK primitive: ReachyMini().goto_target(head=create_head_pose(...),
antennas=[l, r], duration=...). See hello_reachy.py.

DETACHABILITY: reachy_mini is imported only inside ReachyBody.__enter__. If the
SDK isn't installed (or the daemon isn't running), __enter__ degrades to a no-op
body — voice.py and the backend run unchanged, just without motion. The robot is
an optional peripheral, never a hard dependency.

A single threading.Lock serializes goto_target so overlapping calls (a proactive
feed pose landing mid-relay) can't collide.
"""

import threading
import time

# Per-agent signature poses. head kwargs feed create_head_pose(mm=True, degrees=True);
# antennas = [left, right]. First-pass values, tune live on the sim.
POSES = {
    "Chief":         {"head": {"z": 15, "pitch": -6},            "antennas": [0.3, 0.3]},   # heads-up, commanding
    "Hawk":          {"head": {"z": -5, "pitch": 12},            "antennas": [-0.5, -0.5]}, # leaning in, scrutiny
    "Radar":         {"head": {"yaw": -18, "roll": 6},           "antennas": [0.7, -0.7]},  # scanning tilt
    "Bounty Hunter": {"head": {"z": 12, "yaw": 16},              "antennas": [0.6, 0.6]},   # alert hustle
    "Buddy":         {"head": {"z": 8, "roll": 4},               "antennas": [0.4, -0.4]},  # warm idle
}


class ReachyBody:
    """Context manager. `with ReachyBody() as body:` — body.available is False if
    the SDK/sim isn't there, and every motion method becomes a safe no-op."""

    def __init__(self):
        self._mini = None
        self._cm = None
        self._create_head_pose = None
        self._lock = threading.Lock()

    def __enter__(self):
        try:
            from reachy_mini import ReachyMini
            from reachy_mini.utils import create_head_pose
            self._cm = ReachyMini()
            self._mini = self._cm.__enter__()
            self._create_head_pose = create_head_pose
            print("[reachy] body connected")
        except Exception as e:  # SDK missing, daemon down, etc.
            self._mini = None
            print(f"[reachy] no body ({type(e).__name__}: {e}) — running motion as no-op")
        return self

    def __exit__(self, *exc):
        if self._mini is not None and self._cm is not None:
            try:
                self.neutral()
                self._cm.__exit__(*exc)
            except Exception:
                pass

    @property
    def available(self) -> bool:
        return self._mini is not None

    def _goto(self, *, head_kwargs=None, antennas=None, duration=0.6):
        if self._mini is None:
            return
        with self._lock:
            kw = {}
            if head_kwargs is not None:
                kw["head"] = self._create_head_pose(mm=True, degrees=True, **head_kwargs)
            if antennas is not None:
                kw["antennas"] = antennas
            self._mini.goto_target(duration=duration, **kw)

    def play_pose(self, agent: str, duration: float = 0.6):
        p = POSES.get(agent, POSES["Buddy"])
        self._goto(head_kwargs=p["head"], antennas=p["antennas"], duration=duration)

    def neutral(self, duration: float = 0.8):
        self._goto(head_kwargs={}, antennas=[0, 0], duration=duration)

    def thinking_idle(self):
        """Subtle bob + antenna twitch while waiting on a slow model — avoids the
        'is it frozen?' look. Returns immediately if no body."""
        if self._mini is None:
            return
        self._goto(head_kwargs={"z": 6, "pitch": 4}, antennas=[0.2, 0.2], duration=0.4)
        self._goto(head_kwargs={"z": 10, "pitch": -2}, antennas=[-0.2, -0.2], duration=0.4)

    def relay_quote(self, source_agent: str):
        """Visual relay: briefly strike the source agent's pose (Buddy 'channeling'
        them), then settle into Buddy's own pose before she speaks."""
        if self._mini is None:
            return
        self.play_pose(source_agent, duration=0.4)
        time.sleep(0.35)
        self.play_pose("Buddy", duration=0.4)


if __name__ == "__main__":
    # Quick sim check: cycle every agent's signature pose. Needs reachy_mini +
    # a running `reachy-mini-daemon --sim --no-media`.
    with ReachyBody() as body:
        if not body.available:
            print("[reachy] no body available — install reachy_mini and start the sim daemon")
        else:
            for name in POSES:
                print(f"[reachy] pose: {name}")
                body.play_pose(name)
                time.sleep(1.0)
            body.neutral()
            print("[reachy] done")
