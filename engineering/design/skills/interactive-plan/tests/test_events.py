"""Event schema v1: what each role may send, and what is rejected.

Run: python3 -m pytest engineering/design/skills/interactive-plan/tests
"""
import copy
import importlib.util
import json
import pathlib

import pytest

HERE = pathlib.Path(__file__).resolve().parent
SKILL = HERE.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SKILL / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bridge = _load("bridge")


def ok(obj, role):
    good, err, clean = bridge.validate_event(obj, role)
    assert good, err
    return clean


def bad(obj, role):
    good, err, _ = bridge.validate_event(obj, role)
    assert not good
    assert err
    return err


COMMENT = {"v": 1, "kind": "comment", "text": "split this section",
           "anchor": {"section": "overview"}}
RANGE = {"section": "overview", "pid": "/sections/0/blocks/0/text",
         "quote": "State", "start": 0, "end": 5}
SUGGEST = {"v": 1, "kind": "suggest", "anchor": RANGE, "ins": "Write"}


def test_schema_version_is_one_and_matches_schema_file():
    assert bridge.SCHEMA_VERSION == 1
    schema = json.loads((SKILL / "assets" / "event.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["v"]["const"] == bridge.SCHEMA_VERSION
    kinds = set(schema["properties"]["kind"]["enum"])
    assert kinds == set(bridge.ROLE_KINDS["page"]) | set(bridge.ROLE_KINDS["agent"])


# ---- comments, questions, replies, resolve --------------------------------------------

def test_comment_on_a_section_is_accepted():
    assert ok(COMMENT, "page")["anchor"] == {"section": "overview"}


def test_comment_on_a_text_range_is_accepted():
    ev = dict(COMMENT, anchor=dict(RANGE, quote="rendered text may differ in length"))
    clean = ok(ev, "page")
    assert clean["anchor"]["start"] == 0 and clean["anchor"]["end"] == 5


def test_whole_page_note_is_a_comment_on_the_reserved_page_section():
    ev = dict(COMMENT, anchor={"section": "_page"})
    assert ok(ev, "page")["anchor"] == {"section": "_page"}


def test_there_is_no_question_kind():
    bad({"v": 1, "kind": "question", "text": "why a gateway?"}, "page")


def test_reply_is_accepted_from_both_roles():
    ok({"v": 1, "kind": "reply", "to": "e12", "text": "Moved the cap to 8."}, "agent")
    ok({"v": 1, "kind": "reply", "to": "e12", "text": "Thanks, one more point."}, "page")


def test_resolve_and_decide_are_user_only():
    resolve = {"v": 1, "kind": "resolve", "to": "e3", "resolved": True}
    decide = {"v": 1, "kind": "decide", "to": "e3", "decision": "accept"}
    ok(resolve, "page")
    ok(decide, "page")
    ok(dict(decide, decision="reject"), "page")
    bad(resolve, "agent")
    bad(decide, "agent")


def test_decide_value_is_an_enum():
    bad({"v": 1, "kind": "decide", "to": "e3", "decision": "maybe"}, "page")


def test_resolve_needs_a_boolean():
    bad({"v": 1, "kind": "resolve", "to": "e3", "resolved": "yes"}, "page")


# ---- suggestions ----------------------------------------------------------------------

def test_suggest_is_accepted_from_both_roles():
    ok(SUGGEST, "page")
    ok(SUGGEST, "agent")


def test_suggest_with_optional_reason():
    clean = ok(dict(SUGGEST, text="shorter verb"), "agent")
    assert clean["text"] == "shorter verb"


def test_suggest_pure_insertion_and_pure_deletion():
    ok({"v": 1, "kind": "suggest", "ins": " Add a caveat.",
        "anchor": {"section": "overview", "pid": "/sections/0/blocks/0/text",
                   "quote": "", "start": 10, "end": 10}}, "agent")
    ok({"v": 1, "kind": "suggest", "ins": "", "anchor": RANGE}, "agent")


@pytest.mark.parametrize("mutate,why", [
    (lambda e: e["anchor"].pop("pid"), "needs a text path"),
    (lambda e: e["anchor"].pop("start"), "needs start"),
    (lambda e: e["anchor"].pop("end"), "needs end"),
    (lambda e: e["anchor"].update(end=3), "end before start"),
    (lambda e: e["anchor"].update(quote="Sta"), "quote length must equal end-start"),
    (lambda e: e["anchor"].update(start=-1), "negative offset"),
    (lambda e: e["anchor"].update(start=True), "bool offset"),
    (lambda e: e["anchor"].update(pid="sections/0"), "pid must be a JSON pointer"),
    (lambda e: e.update(ins="x" * 2001), "ins too long"),
    (lambda e: e.update(ins=3), "ins type"),
    (lambda e: e.update(ins="State", anchor=dict(RANGE, quote="x", start=2, end=2)),
     "an insertion point cannot carry a quote"),
    (lambda e: e.update(ins="State"), "ins equal to quote changes nothing"),
    (lambda e: e.update(ins="", anchor=dict(RANGE, quote="", start=2, end=2)),
     "empty suggestion changes nothing"),
])
def test_bad_suggestions_rejected(mutate, why):
    ev = copy.deepcopy(SUGGEST)
    mutate(ev)
    bad(ev, "page")


# ---- ephemeral page events --------------------------------------------------------------

@pytest.mark.parametrize("ev", [
    {"v": 1, "kind": "pointer", "target": {"section": "tiers", "pid": "/sections/1/blocks/2", "excerpt": "Lead"}},
    {"v": 1, "kind": "selection", "section": "tests", "pid": "/sections/3/blocks/1", "text": "abc"},
    {"v": 1, "kind": "selection", "section": "", "pid": "", "text": ""},
    {"v": 1, "kind": "presence", "sharing": {"pointer": True, "selection": False},
     "visible": True, "typing": False, "mode": "editing"},
    {"v": 1, "kind": "presence", "sharing": {"pointer": True, "selection": True},
     "visible": True, "typing": True, "mode": "suggesting"},
])
def test_ephemeral_page_events_are_accepted(ev):
    assert ok(ev, "page")["kind"] == ev["kind"]


def test_presence_mode_is_an_enum_and_typing_a_bool():
    base = {"v": 1, "kind": "presence", "sharing": {"pointer": True, "selection": True},
            "visible": True, "typing": False, "mode": "editing"}
    bad(dict(base, mode="viewing"), "page")
    bad(dict(base, typing="yes"), "page")
    missing = dict(base)
    missing.pop("mode")
    bad(missing, "page")


def test_pointer_excerpt_and_selection_text_are_bounded():
    bad({"v": 1, "kind": "pointer",
         "target": {"section": "a", "pid": "/a", "excerpt": "x" * 161}}, "page")
    bad({"v": 1, "kind": "selection", "section": "a", "pid": "/a", "text": "x" * 501}, "page")


# ---- agent events -------------------------------------------------------------------------

def test_status_from_agent_is_accepted():
    ok({"v": 1, "kind": "status", "state": "working", "text": "editing plan.json"}, "agent")


def test_status_state_is_an_enum():
    bad({"v": 1, "kind": "status", "state": "panic", "text": ""}, "agent")


def test_page_cannot_send_status():
    bad({"v": 1, "kind": "status", "state": "idle", "text": ""}, "page")


@pytest.mark.parametrize("ev", [
    COMMENT,
    {"v": 1, "kind": "pointer", "target": {"section": "a", "pid": "/a", "excerpt": "x"}},
    {"v": 1, "kind": "selection", "section": "a", "pid": "/a", "text": "x"},
])
def test_agent_cannot_send_page_only_kinds(ev):
    bad(ev, "agent")


# ---- generic hygiene ------------------------------------------------------------------------

@pytest.mark.parametrize("mutate,why", [
    (lambda e: e.update(v=2), "version"),
    (lambda e: e.pop("v"), "missing version"),
    (lambda e: e.update(kind="exec"), "unknown kind"),
    (lambda e: e.update(extra="x"), "unknown field"),
    (lambda e: e.update(text=""), "empty comment"),
    (lambda e: e.update(text="x" * 2001), "comment too long"),
    (lambda e: e.update(text=5), "text type"),
    (lambda e: e.update(text="a\x00b"), "control character"),
    (lambda e: e.update(anchor={}), "anchor needs section"),
    (lambda e: e.update(anchor={"section": "a b"}), "section id charset"),
    (lambda e: e.update(anchor={"section": "a", "quote": "x" * 501}), "quote too long"),
    (lambda e: e.update(anchor={"section": "a", "html": "<b>"}), "unknown anchor field"),
    (lambda e: e.update(anchor={"section": "a", "start": 1}), "range needs pid and end"),
])
def test_bad_comments_rejected(mutate, why):
    ev = copy.deepcopy(COMMENT)
    mutate(ev)
    bad(ev, "page")


def test_reply_needs_a_thread_id_and_bounded_text():
    bad({"v": 1, "kind": "reply", "text": "no target"}, "agent")
    bad({"v": 1, "kind": "reply", "to": "e1", "text": "x" * 4001}, "agent")
    bad({"v": 1, "kind": "reply", "to": "../etc", "text": "hi"}, "agent")


def test_non_object_rejected():
    bad([], "page")
    bad("comment", "agent")
