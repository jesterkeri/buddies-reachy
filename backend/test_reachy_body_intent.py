"""Tests for triage.is_body_intent — the chat NLU that turns "start reachy" into
a fixed supervisor action. A match SPAWNS a local process, so the negatives
(especially the generic-noun false positives Codex flagged) matter as much as the
positives. The anchor must be Reachy/robot/body-specific.
"""
from __future__ import annotations

import triage


def test_start_sim_phrases():
    for msg in [
        "start reachy",
        "wake up Reachy in the simulator",
        "boot the reachy simulation please",
        "fire up the reachy sim",
        "spin up reachy sim",
        "start the robot in the sim",
    ]:
        detected, action = triage.is_body_intent(msg)
        assert detected and action == "start-sim", msg


def test_start_hardware_phrases():
    for msg in [
        "connect the reachy hardware",
        "wake up the physical robot",
        "plug in the reachy hardware",
        "connect the robot hardware",
        "connect reachy over usb",
    ]:
        detected, action = triage.is_body_intent(msg)
        assert detected and action == "start-hardware", msg


def test_bare_start_defaults_to_sim_not_hardware():
    # anchor present but no "sim"/"hardware" word -> never auto-touch hardware
    for msg in ["wake up reachy", "start reachy", "connect reachy", "boot the robot"]:
        detected, action = triage.is_body_intent(msg)
        assert detected and action == "start-sim", msg


def test_stop_phrases():
    for msg in [
        "stop reachy",
        "shut down reachy",
        "put reachy to sleep",
        "disconnect the robot",
        "turn off reachy",
        "stop the reachy sim",
    ]:
        detected, action = triage.is_body_intent(msg)
        assert detected and action == "stop", msg


def test_stop_wins_over_start_word():
    # "stop the reachy sim" has no start verb; must not be read as start-sim
    detected, action = triage.is_body_intent("stop the reachy sim")
    assert detected and action == "stop"


def test_generic_nouns_do_not_spawn():
    # Codex MAJOR repros: generic 'hardware'/'simulation'/'daemon' with no
    # robot-specific anchor must NOT control the body.
    for msg in [
        "connect my hardware wallet",
        "run a simulation of this queue",
        "stop the daemon after tests",
        "start the dev server simulator",
        "let's simulate the order flow before we ship",
        "shut down the build daemon",
    ]:
        detected, _ = triage.is_body_intent(msg)
        assert not detected, msg


def test_negatives_no_anchor_or_no_verb():
    for msg in [
        "stop worrying so much",
        "how do I start writing tests?",
        "tell me about reachy mini",   # anchor but no control verb
        "what can the robot do?",      # anchor but no control verb
        "",
    ]:
        detected, _ = triage.is_body_intent(msg)
        assert not detected, msg


def test_ambiguous_both_verbs_does_not_act():
    # both a stop and a start verb -> hand it to chat, don't spawn anything
    detected, _ = triage.is_body_intent("stop and restart the reachy sim")
    assert not detected
