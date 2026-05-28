"""Agent registry. Each agent = name + system prompt + a Reachy signature pose
(consumed by the detachable reachy adapter in 3F; ignored when headless)."""

from dataclasses import dataclass, field

from agents.prompts import SYSTEM_PROMPTS, AGENT_NAMES


@dataclass(frozen=True)
class Agent:
    name: str
    system: str
    # Reachy head/antenna pose (placeholder values; tuned in 3F). Units per SDK.
    signature_pose: dict = field(default_factory=dict)


# Signature poses are first-pass guesses; the reachy adapter (3F) maps these to
# create_head_pose()/goto_target(). Headless backend never reads them.
_POSES = {
    "Chief":         {"pitch": 0.0,  "yaw": 0.0,  "antennas": "up"},
    "Hawk":          {"pitch": 0.15, "yaw": 0.0,  "antennas": "back"},
    "Radar":         {"pitch": 0.0,  "yaw": -0.2, "antennas": "wide"},
    "Bounty Hunter": {"pitch": -0.1, "yaw": 0.15, "antennas": "alert"},
    "Buddy":         {"pitch": 0.05, "yaw": 0.0,  "antennas": "sway"},
}

AGENTS: dict[str, Agent] = {
    name: Agent(name=name, system=SYSTEM_PROMPTS[name], signature_pose=_POSES[name])
    for name in AGENT_NAMES
}
