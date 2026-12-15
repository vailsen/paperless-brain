"""The live steps at the top of an answer: only tool calls are stations of their own."""
import re

from app_ui.pages.chat import live_steps_html, push_live_step


def _dots(steps):
    html = live_steps_html(steps, "")
    return [(n, t) for n, t in re.findall(r'class="dot">(\d*)</span></span><span class="t">([^<]*)', html)]


def test_thinking_turns_into_the_tool_call_it_leads_to():
    steps: list[dict] = []
    push_live_step(steps, "Thinking", kind="think")
    assert _dots(steps) == [("1", "Thinking")]                 # the number of the call it may become
    push_live_step(steps, "Searching", ": invoices")
    assert _dots(steps) == [("1", "Searching")]                # not a step of its own
    push_live_step(steps, "Reading", ": #12")                  # a second call in the same round
    assert _dots(steps) == [("1", "Searching"), ("2", "Reading")]
    push_live_step(steps, "Thinking", kind="think")
    assert not push_live_step(steps, "Thinking", kind="think")  # more thinking changes nothing
    assert _dots(steps)[-1] == ("3", "Thinking")
    push_live_step(steps, "Writing the answer", kind="write")
    assert _dots(steps) == [("1", "Searching"), ("2", "Reading"), ("", "Writing the answer")]
    assert all(s["kind"] != "think" for s in steps)


def test_the_last_four_keep_their_call_numbers():
    steps: list[dict] = []
    for k in range(6):
        push_live_step(steps, "Thinking", kind="think")
        push_live_step(steps, f"Tool {k}")
    push_live_step(steps, "Thinking", kind="think")
    assert _dots(steps) == [("4", "Tool 3"), ("5", "Tool 4"), ("6", "Tool 5"), ("7", "Thinking")]
    assert live_steps_html(steps, "").count("is-now") == 1


def test_the_same_tool_twice_is_two_calls():
    steps: list[dict] = []
    push_live_step(steps, "Searching")
    push_live_step(steps, "Searching")
    assert _dots(steps) == [("1", "Searching"), ("2", "Searching")]
