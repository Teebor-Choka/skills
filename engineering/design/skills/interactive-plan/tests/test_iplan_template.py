"""Template UX rules and draft safety.

The structural tests read the template text. The behaviour test runs the template's own
`plan-draft` script under node (skipped when node is not installed) against a fake storage and
fake key events, including a "reload" that builds a second instance on the same storage.
Pixel-level layout (control heights, wrapping, independent scrolling, density) is measured in a real
browser with tests/browser/*.js; see tests/browser/README.md.

Run: python3 -m pytest engineering/design/skills/interactive-plan/tests
"""
import pathlib
import re
import shutil
import subprocess

import pytest

HERE = pathlib.Path(__file__).resolve().parent
SKILL = HERE.parent
TEMPLATE = (SKILL / "assets" / "template.html").read_text(encoding="utf-8")
STATIC = TEMPLATE.split("<script", 1)[0]  # markup before any script: what exists at load time
SIDE = re.search(r'<aside class="side" id="panel"[^>]*>(.*?)</aside>', STATIC, re.S)
SIDE = SIDE.group(1) if SIDE else ""
# the CSS that styles the side window, from its header comment to the narrow-screen block
SIDE_CSS = TEMPLATE.split("/* the side window:", 1)[1].split("/* narrow screens:", 1)[0] if "/* the side window:" in TEMPLATE else ""


def fn(name, end):
    """Source of one function: from `function name` up to the next `function end`."""
    return TEMPLATE.split(f"function {name}", 1)[1].split(f"function {end}", 1)[0]


def css(selector):
    """The declaration block of the first rule that starts with `selector {`."""
    m = re.search(r"(?:^|[}\n])\s*" + re.escape(selector) + r" \{([^}]*)\}", TEMPLATE)   # a rule that starts with this selector
    assert m, f"no CSS rule for {selector}"
    return m.group(1)


def token(name, block=":root"):
    body = re.search(re.escape(block) + r" \{([^}]*)\}", TEMPLATE).group(1)
    m = re.search(re.escape(name) + r":\s*([^;]+);", body)
    assert m, f"no token {name} in {block}"
    return m.group(1).strip()


# ---- layout: a plan pane and a docked side window, each scrolling on its own ------------------------

def test_the_file_is_kept_as_written_by_the_formatter():
    assert "<!-- prettier-ignore -->" in TEMPLATE.split("<html", 1)[0]


def test_side_window_is_docked_beside_the_plan_not_floating():
    assert STATIC.count("<aside") == 1 and SIDE
    assert re.search(r'<div class="app" id="app">\s*<div class="planpane" id="planpane">', STATIC)
    assert re.search(r"</div>\s*<aside class=\"side\" id=\"panel\"", STATIC)
    assert "grid-template-columns: minmax(0, 1fr) var(--side-w)" in css(".app")
    assert "--side-w: 380px" in css(":root")
    assert "height: 100vh" in css(".app") or "height: 100dvh" in css(".app")
    assert "position: fixed" not in css(".side")


def test_plan_and_threads_scroll_independently():
    assert "overflow: hidden" in css("html, body")
    assert "overflow-y: auto" in css(".planpane")
    assert "overflow-y: auto" in css(".scroller")
    assert "overflow: hidden" in css(".side") and "flex-direction: column" in css(".side")
    assert "overscroll-behavior: contain" in css(".scroller")
    assert "overscroll-behavior: contain" in css(".planpane")


def test_on_narrow_screens_the_side_window_is_a_full_height_overlay_with_a_toggle():
    media = TEMPLATE.split("@media (max-width: 999px)", 1)[1].split("@media", 1)[0]
    assert "position: fixed" in media and "inset: 0" in media
    assert 'id="opensrail"' in STATIC and 'id="railtoggle"' in SIDE
    assert "classList.toggle('side-closed'" in TEMPLATE


def test_message_list_starts_at_the_bottom_with_the_composer_pinned_under_it():
    assert re.search(r'id="msglist"[^>]*>\s*<div class="spacer"', SIDE)
    assert "flex: 1 1 auto" in css(".spacer")
    assert "flex-direction: column" in css(".scroller")
    assert SIDE.index('class="phead"') < SIDE.index('id="msglist"') < SIDE.index('id="jumpl"') < SIDE.index('id="askform"')
    assert "flex: none" in css(".composer")


def test_list_sticks_to_the_newest_unless_the_user_scrolled_up():
    assert "PlanDraft.nearBottom" in TEMPLATE
    assert "scrollTop = " in TEMPLATE and "scrollHeight" in TEMPLATE
    assert 'id="jumpl"' in SIDE and "Jump to latest" in TEMPLATE


def test_no_thread_page_and_no_replies_link():
    for gone in ('id="threadview"', 'id="pback"', 'id="jumpt"', "openThread", "closeThread", "'link replies'", "'link resolve'"):
        assert gone not in TEMPLATE, gone


# ---- a design system: type scale, spacing scale, one control height, real contrast -------------------

def test_two_type_sizes_and_no_tiny_text_in_the_side_window():
    assert token("--fs-ui") == "13px" and token("--fs-read") == "14px"
    assert float(token("--lh-ui")) >= 1.35 and float(token("--lh-read")) >= 1.45
    for size in re.findall(r"font-size:\s*([0-9.]+)(px|rem|em)", SIDE_CSS):
        px = float(size[0]) * (16 if size[1] == "rem" else 1)
        assert px >= 13, f"font-size {''.join(size)} is below 13px in the side window"
    assert "font-size: var(--fs-ui)" in css(".side") and "line-height: var(--lh-ui)" in css(".side")
    assert "font-size: var(--fs-read)" in css(".conv") and "line-height: var(--lh-read)" in css(".conv")


def test_spacing_uses_only_the_4_8_12_16_scale():
    assert [token(f"--s{i}") for i in (1, 2, 3, 4)] == ["4px", "8px", "12px", "16px"]
    for prop, value in re.findall(r"\b((?:padding|margin|gap|row-gap|column-gap)(?:-[a-z]+)?):\s*([^;}]+)", SIDE_CSS):
        for part in value.split():
            assert part in ("0", "auto") or part.startswith("var(--s"), f"{prop}: {value} leaves the spacing scale"


def test_one_shared_control_height_of_28px():
    assert "--ctl: 28px" in css(":root")
    for sel in (".btn", ".tab", ".pill"):
        assert "var(--ctl)" in css(sel), sel
    assert "white-space: nowrap" in css(".btn") and "white-space: nowrap" in css(".tab")
    assert "font-size: var(--fs-ui)" in css(".btn") or "font-size: 13px" in css(".btn")


def _lum(hexcolor):
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("block", [":root", ':root[data-theme="dark"]'])
def test_text_colors_meet_4_5_to_1_contrast_in_both_themes(block):
    """WCAG 2.2 success criterion 1.4.3 asks 4.5:1 for body text."""
    t = lambda n: token(n, block) if block != ":root" or True else None
    def get(name):
        try:
            return token(name, block)
        except AssertionError:
            return token(name, ":root")
    pairs = [("--fg", "--surface"), ("--fg", "--bg"), ("--muted", "--surface"), ("--muted", "--bg"), ("--t1", "--surface"),
             ("--t2", "--surface"), ("--t3", "--surface"), ("--deny", "--surface"), ("--ok", "--surface"),
             ("--fg", "--t3-bg"), ("--t1", "--t1-bg"), ("--t2", "--t2-bg"), ("--on-accent", "--t1"), ("--on-accent", "--ok")]
    for fg, bg in pairs:
        r = _ratio(get(fg), get(bg))
        assert r >= 4.5, f"{fg} on {bg} is {r:.2f}:1 in {block}"


# ---- two densities: a collapsed two-line preview, an accordion conversation ---------------------------

def test_a_collapsed_thread_is_a_two_line_preview_row():
    body = fn("newCard", "syncRail")
    for cls in ("'l1'", "'l2'", "'dot'", "'rt'", "'when'", "'chip'", "'cnt'", "'lp'"):
        assert cls in body, cls
    for sel in (".rt", ".lp"):
        rule = css(sel)
        assert "white-space: nowrap" in rule and "text-overflow: ellipsis" in rule and "overflow: hidden" in rule, sel
    assert "var(--s2) var(--s3)" in css(".prev")


def test_at_least_five_collapsed_threads_fit_in_a_600px_list():
    line = float(token("--fs-ui").rstrip("px")) * float(token("--lh-ui"))
    pad = float(token("--s2").rstrip("px")) * 2
    row = 2 * line + pad + 1                                  # two lines, vertical padding, the 1px separator
    assert 600 // row >= 5, f"a collapsed row is {row:.1f}px, so only {int(600 // row)} fit in 600px"
    assert row <= 64


def test_the_selected_thread_expands_in_place_and_the_preview_steps_aside():
    assert "display: none" in css(".th.sel .prev")
    assert "display: block" in css(".th.sel .conv")
    assert "display: none" in css(".conv")
    assert "classList.toggle('sel'" in fn("updateCard", "newCard")
    assert "aria-expanded" in fn("updateCard", "newCard")


def test_conversation_shows_section_and_a_slim_quote_then_grouped_messages():
    body = fn("newCard", "syncRail")
    for cls in ("'chead'", "'sec'", "'cq'", "'msgs'", "'rootgrp'", "'reps'"):
        assert cls in body, cls
    cq = css(".cq")
    assert "border-left: 2px solid" in cq and "-webkit-line-clamp: 3" in cq
    add = fn("addMessage", "updateCard")
    assert "dataset.author !== m.author" in add                         # consecutive messages by one author share an author line
    assert "'ah'" in add and "'msg'" in add


def test_replies_are_indented_with_a_thin_left_rule():
    reps = css(".reps")
    assert "border-left: 2px solid" in reps and "padding-left: var(--s3)" in reps


def test_authors_are_separated_by_space_not_boxes():
    assert "margin-top: var(--s3)" in css(".grp + .grp") and "margin-top: var(--s3)" in css(".rootgrp + .reps")
    assert not re.search(r"\.grp \{[^}]*(box-shadow|background|border)", TEMPLATE)     # no bubble or box per author


def test_avatars_are_rounded_squares_with_distinct_user_and_agent_colors():
    rule = css(".av")
    assert re.search(r"border-radius: \d+px", rule) and "50%" not in rule
    user_bg = re.search(r"\.av\.user \{[^}]*background: ([^;]+);", TEMPLATE).group(1)
    agent_bg = re.search(r"\.av\.agent \{[^}]*background: ([^;]+);", TEMPLATE).group(1)
    assert user_bg != agent_bg


def test_reply_composer_and_resolve_sit_at_the_bottom_of_the_expanded_thread():
    place = fn("placeReplyForm", "selectThread")
    assert "appendChild(replyform)" in place and "rhold.appendChild(replyform)" in place
    assert re.search(r'<div class="rhold" id="rhold"[^>]*hidden[^>]*>\s*<form class="rform" id="replyform"', STATIC)
    row = re.search(r'<form class="rform" id="replyform">.*?</form>', STATIC, re.S).group(0)
    assert re.search(r'id="rresolve"[^>]*>Resolve<', row) and row.index('id="rresolve"') < row.index('type="submit"')
    handler = TEMPLATE.split("$('rresolve').addEventListener('click'", 1)[1].split("});", 1)[0]
    assert "kind: 'resolve'" in handler and "selId" in handler and "deselectThread()" in handler and "showResolved" in handler


def test_clicking_a_row_selects_it_and_opens_its_reply_composer():
    assert "selectThread(t.id, true)" in fn("newCard", "syncRail")
    sel = fn("selectThread", "deselectThread")
    assert "placeReplyForm()" in sel and "rq.value = draft.get('reply:' + id)" in sel and "rq.focus(" in sel


def test_cards_are_updated_in_place_never_rebuilt():
    assert "cards[t.id] = newCard(t)" in TEMPLATE
    assert "function updateCard" in TEMPLATE and "function newCard" in TEMPLATE


def test_unread_dot_and_relative_time_are_on_the_preview():
    body = fn("updateCard", "newCard")
    assert "classList.toggle('unread'" in body and "PlanDraft.relTime(" in body
    assert "isUnread && !isSel" in body
    assert "PlanDraft.unread" in TEMPLATE


# ---- navigation without noise -------------------------------------------------------------------------

def test_slim_top_bar_has_filter_tabs_with_counts_on_one_row():
    head = SIDE.split('id="msglist"', 1)[0]
    assert len(re.findall(r'role="tab"', head)) == 3
    for k in ("open", "unread", "resolved"):
        assert f'id="tab-{k}"' in head and f'data-tab="{k}"' in head
    assert head.count('class="n"') == 3
    bar = css(".phead")
    assert "padding: var(--s1) var(--s2)" in bar and "min-height: 36px" in bar
    assert "Resolved: " not in head and "ptitle" not in head


def test_threads_are_ordered_by_latest_activity_without_moving_nodes():
    rail = fn("syncRail", "lastTs")
    assert "style.order" in rail and "lastTs(a)" in rail
    assert "insertBefore(el" not in rail                          # moving a card would blur a draft inside it
    assert "order: -1" in css(".spacer")


def test_tabs_filter_the_list_but_never_hide_the_open_thread():
    rail = fn("syncRail", "lastTs")
    assert "PlanDraft.tabHas(" in rail and "t.id === selId" in rail
    assert "showResolved = tab === 'resolved'" in TEMPLATE


def test_keyboard_j_k_move_between_threads_and_r_replies():
    handler = TEMPLATE.split("function stepThread", 1)[1]
    assert "'j'" in handler and "'k'" in handler and "'r'" in handler
    assert "TEXTAREA" in handler and "INPUT" in handler               # never while typing
    assert "PlanDraft.step(" in TEMPLATE
    assert "rq.focus()" in handler


def test_hover_and_selection_highlight_the_anchor_and_scroll_the_plan_to_it():
    assert "anchor-hover" in TEMPLATE and "anchor-on" in TEMPLATE
    assert "mouseenter" in fn("newCard", "syncRail") and "mouseleave" in fn("newCard", "syncRail")
    sel = fn("selectThread", "deselectThread")
    assert "scrollPlanTo(" in sel
    assert "applyAnchors()" in fn("syncRail", "lastTs")
    assert re.search(r"\.anchor-on \{[^}]*background", TEMPLATE) and re.search(r"\.anchor-hover \{", TEMPLATE)


def test_the_plan_shows_small_margin_markers_per_thread_and_no_inline_badges():
    assert 'id="margin"' in STATIC and "function layoutMarkers" in TEMPLATE
    assert re.search(r"\.mk \{[^}]*border-radius: 50%", TEMPLATE)
    assert "badge(" not in TEMPLATE and "'tb'" not in TEMPLATE
    assert "scheduleMarkers()" in fn("syncRail", "lastTs")


# ---- keyboard: Enter, Shift+Enter, Cmd or Ctrl+Enter ----------------------------------------------

def test_main_composer_sends_with_enter_and_cmd_or_ctrl_enter():
    body = TEMPLATE.split("q.addEventListener('keydown'", 1)[1].split("});", 1)[0]
    assert "PlanDraft.sendKey(e, 'chat')" in body and "requestSubmit" in body


def test_reply_composer_sends_with_enter_and_cmd_or_ctrl_enter():
    body = TEMPLATE.split("rq.addEventListener('keydown'", 1)[1].split("});", 1)[0]
    assert "PlanDraft.sendKey(e, 'chat')" in body and "requestSubmit" in body


def test_new_thread_bubble_sends_with_cmd_or_ctrl_enter_and_enter_adds_a_line():
    body = TEMPLATE.split("ctext.addEventListener('keydown'", 1)[1].split("});", 1)[0]
    assert "PlanDraft.sendKey(e, 'bubble')" in body and "csave" in body


def test_every_composer_shows_its_shortcut():
    for hint in ('id="qhint"', 'id="rqhint"', 'id="chint"'):
        assert hint in STATIC, hint
    assert "PlanDraft.shortcutLabel" in TEMPLATE
    assert "isComposing" in TEMPLATE


# ---- composer behaviour ---------------------------------------------------------------------------

def test_static_textareas_are_the_two_composers_and_the_selection_bubble():
    assert re.findall(r"<textarea[^>]*id=\"(\w+)\"", STATIC) == ["q", "rq", "ctext"]
    assert re.findall(r"<textarea[^>]*id=\"(\w+)\"", SIDE) == ["q", "rq"]
    assert "askfab" not in TEMPLATE
    assert not re.findall(r'<input[^>]*type="text"', TEMPLATE)
    assert 'rows="2"' in re.search(r'<textarea id="q"[^>]*>', STATIC).group(0)


def test_composer_message_becomes_a_whole_page_thread_and_keeps_focus():
    body = TEMPLATE.split("askform.addEventListener('submit'", 1)[1].split("});", 1)[0]
    assert "anchor: { section: '_page' }" in body and "kind: 'comment'" in body
    assert "draft.clear('ask')" in body
    assert "q.focus()" in body and body.count(".focus(") == 1


def test_thread_reply_sends_a_reply_and_keeps_focus():
    body = TEMPLATE.split("replyform.addEventListener('submit'", 1)[1].split("});", 1)[0]
    assert "kind: 'reply'" in body and "to: id" in body
    assert "draft.clear('reply:' + id)" in body
    assert "rq.focus()" in body and body.count(".focus(") == 1


def test_agent_replies_never_move_focus_or_the_reply_form():
    for start, end in (("addMessage", "newCard"), ("syncRail", "lastTs")):
        part = fn(start, end)
        assert ".focus(" not in part, start
        assert "placeReplyForm" not in part, start
        assert "textContent = ''" not in part, start


def test_replies_to_the_open_thread_are_appended_at_once_and_other_threads_only_get_a_marker():
    body = fn("updateCard", "newCard")
    assert "for (var i = have; i < t.messages.length" in body and "addMessage(el, t, i)" in body
    assert "isUnread && !isSel" in body
    assert "markSeen" in fn("syncRail", "lastTs")


def test_a_new_reply_is_scrolled_into_view_only_when_the_user_is_near_the_bottom():
    rail = fn("syncRail", "lastTs")
    assert "PlanDraft.shouldReveal(" in rail and "scrollIntoView" in rail and "wasNear" in rail
    assert "return added" in fn("updateCard", "newCard")


def test_only_the_user_side_resolves_and_the_page_never_posts_agent_kinds():
    assert "'resolve'" in TEMPLATE and "'decide'" in TEMPLATE
    assert "kind: 'status'" not in TEMPLATE


def test_suggestions_render_inline_with_accept_and_reject():
    for needle in ("sg-del", "sg-ins", "Accept", "Reject", "createElement('del')", "createElement('ins')"):
        assert needle in TEMPLATE, needle


def test_selection_toolbar_offers_comment_and_suggest_edit():
    assert 'id="selcomment"' in STATIC and 'id="selsuggest"' in STATIC


def test_popups_are_positioned_from_the_viewport_because_the_plan_scrolls_in_a_pane():
    assert "position: fixed" in css(".seltool") and "position: fixed" in css(".cbub")
    assert "scrollX" not in TEMPLATE and "window.scrollY" not in TEMPLATE and "scrollTo(" not in TEMPLATE.replace("planpane.scrollTop", "")


def test_mode_toggle_and_sharing_indicator_exist():
    assert 'id="mode"' in STATIC
    assert 'id="share"' in STATIC and 'id="sharepause"' in STATIC


def test_no_hosted_runtime_and_no_absolute_fetches():
    assert "claude.use" not in TEMPLATE and "window.claude" not in TEMPLATE
    for arg in re.findall(r"fetch\(([^)]*)", TEMPLATE):
        assert "http" not in arg, arg


def test_live_reload_waits_for_the_user_to_stop_typing():
    assert "IDLE_MS" in TEMPLATE and "idleOk" in TEMPLATE


def test_token_leaves_the_address_bar_and_the_page_works_without_it():
    assert "history.replaceState" in TEMPLATE
    assert "sessionStorage" not in TEMPLATE
    assert "if (TOKEN)" in TEMPLATE
    assert "Open this page from the address" not in TEMPLATE
    for line in re.findall(r"new EventSource\(([^)]*)\)", TEMPLATE):
        assert "TOKEN ?" in line or "TOKEN" not in line


def test_open_page_reloads_itself_when_the_template_changes():
    assert "addEventListener('template'" in TEMPLATE
    body = fn("applyTemplate", "connect")
    assert "PlanDraft.idleOk" in body and "location.reload()" in body


# ---- partial refresh ---------------------------------------------------------------------------------

def test_content_edits_patch_changed_blocks_in_place_and_never_reload():
    body = fn("loadContent", "applyContent")
    assert "patchDoc(" in body
    assert "render()" not in body and "location.reload" not in body
    assert TEMPLATE.count("location.reload()") == 1


def test_unchanged_blocks_keep_their_dom_nodes():
    body = fn("patchDoc", "flashChanged")
    assert "blockSig(" in body and "PlanDraft.planPatch" in body and "replaceWith" in body


def test_changed_blocks_flash_and_reduced_motion_is_respected():
    assert "function flashChanged" in TEMPLATE and "'changed'" in TEMPLATE
    assert re.search(r"\.changed \{", TEMPLATE)
    assert re.search(r"prefers-reduced-motion: reduce\) \{[^}]*\.changed", TEMPLATE)


def test_anchors_that_lost_their_text_are_marked_outdated_not_dropped():
    assert "outdated" in TEMPLATE
    assert "detached[t.id] = true" in fn("buildMarks", "diagram")


def test_template_fallback_saves_and_restores_scroll_and_panel_state():
    body = fn("applyTemplate", "connect")
    assert "scrollTop" in body and "setUi" in body
    assert "ui.scroll" in TEMPLATE


def test_doc_patch_waits_while_the_user_holds_a_selection():
    assert "function docBusy" in TEMPLATE
    assert "getSelection" in fn("docBusy", "marksSig")


def test_browser_measurement_scripts_ship_with_the_tests():
    script = (HERE / "browser" / "header-metrics.js").read_text(encoding="utf-8")
    assert "--side-w" in script and "320px" in script and "380px" in script
    assert "wraps" in script and "heights" in script
    dense = (HERE / "browser" / "compactness.js").read_text(encoding="utf-8")
    assert "600" in dense and "visibleRows" in dense and "fontSize" in dense and "lineHeight" in dense
    assert (HERE / "browser" / "README.md").exists()


# ---- behaviour under node ---------------------------------------------------------------------------

NODE = shutil.which("node")

DRIVER = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const m = html.match(/<script id="plan-draft">([\s\S]*?)<\/script>/);
assert(m, 'plan-draft script not found');
vm.runInThisContext(m[1]);
const make = () => { const d = {}; return {
  d, getItem: k => (k in d ? d[k] : null), setItem: (k, v) => { d[k] = String(v); }, removeItem: k => { delete d[k]; } }; };

// a reload keeps every draft, including the one for each thread
let store = make();
let a = PlanDraft(store, 'k');
a.set('ask', 'why a gateway?');
a.set('reply:e3', 'half a sentence');
a.set('reply:e9', 'another thread draft');
a.set('new', 'a comment in progress');
a.setUi({ mode: 'suggesting', pending: { kind: 'comment', anchor: { section: 'tiers' } }, tab: 'unread', thread: 'e3' });
let b = PlanDraft(store, 'k');                   // the "reloaded" page
assert.strictEqual(b.get('ask'), 'why a gateway?');
assert.strictEqual(b.get('reply:e3'), 'half a sentence');
assert.strictEqual(b.get('reply:e9'), 'another thread draft');
assert.strictEqual(b.get('new'), 'a comment in progress');
assert.strictEqual(b.ui().mode, 'suggesting');
assert.strictEqual(b.ui().thread, 'e3');
assert.strictEqual(b.ui().tab, 'unread');
assert.deepStrictEqual(b.ui().pending, { kind: 'comment', anchor: { section: 'tiers' } });

// sending clears one draft and leaves the others
b.clear('ask');
assert.strictEqual(PlanDraft(store, 'k').get('ask'), '');
assert.strictEqual(PlanDraft(store, 'k').get('reply:e3'), 'half a sentence');
b.set('reply:e3', ''); b.set('reply:e9', '');
assert.deepStrictEqual(PlanDraft(store, 'k').names().sort(), ['new']);
assert.strictEqual(PlanDraft(store, 'other').get('new'), '');

// storage that throws never breaks the page
const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); }, removeItem() { throw new Error('denied'); } };
const c = PlanDraft(broken, 'k');
c.set('ask', 'x'); c.set('gone', 'y'); c.clear('gone'); c.setUi({ mode: 'editing' });
assert.strictEqual(c.get('ask'), 'x');
assert.strictEqual(c.get('gone'), '');
assert.strictEqual(PlanDraft(broken, 'k').get('ask'), '');

// corrupt or hostile stored data is ignored
const bad = make(); bad.d.k = '{not json';
assert.strictEqual(PlanDraft(bad, 'k').get('ask'), '');
const odd = make(); odd.d.k = JSON.stringify({ ask: 5, 'reply:e1': { x: 1 }, ui: 'str' });
const o = PlanDraft(odd, 'k');
assert.strictEqual(o.get('ask'), ''); assert.strictEqual(o.get('reply:e1'), '');
assert.deepStrictEqual(o.ui(), {});

// unread: the newest message is the agent's and the user has seen fewer messages than exist
const th = { id: 'e1', status: 'open', messages: [{ author: 'user' }, { author: 'agent' }] };
assert.strictEqual(PlanDraft.unread(th, {}), true);
assert.strictEqual(PlanDraft.unread(th, undefined), true);
assert.strictEqual(PlanDraft.unread(th, { e1: 2 }), false);
assert.strictEqual(PlanDraft.unread({ id: 'e2', messages: [{ author: 'user' }] }, {}), false);
assert.strictEqual(PlanDraft.unread({ id: 'e3', messages: [] }, {}), false);

// the filter tabs
const done = { id: 'e5', status: 'resolved', messages: [{ author: 'user' }, { author: 'agent' }] };
assert.strictEqual(PlanDraft.tabHas(th, 'open', {}), true);
assert.strictEqual(PlanDraft.tabHas(th, 'unread', {}), true);
assert.strictEqual(PlanDraft.tabHas(th, 'unread', { e1: 2 }), false);
assert.strictEqual(PlanDraft.tabHas(th, 'resolved', {}), false);
assert.strictEqual(PlanDraft.tabHas(done, 'open', {}), false);
assert.strictEqual(PlanDraft.tabHas(done, 'unread', {}), false);   // a resolved thread is never "unread"
assert.strictEqual(PlanDraft.tabHas(done, 'resolved', {}), true);

// relative time
const T = Date.parse('2026-12-31T14:00:00Z');
assert.strictEqual(PlanDraft.relTime('2026-12-31T13:59:50Z', T), 'now');
assert.strictEqual(PlanDraft.relTime('2026-12-31T13:55:00Z', T), '5m');
assert.strictEqual(PlanDraft.relTime('2026-12-31T11:00:00Z', T), '3h');
assert.strictEqual(PlanDraft.relTime('2026-12-28T14:00:00Z', T), '3d');
assert.strictEqual(PlanDraft.relTime('2026-11-02T14:00:00Z', T), 'Nov 2');
assert.strictEqual(PlanDraft.relTime('not a date', T), '');

// j and k step through the visible threads in order, clamped at the ends
const ids = ['a', 'b', 'c'];
assert.strictEqual(PlanDraft.step(ids, null, 1), 'a');
assert.strictEqual(PlanDraft.step(ids, null, -1), 'c');
assert.strictEqual(PlanDraft.step(ids, 'a', 1), 'b');
assert.strictEqual(PlanDraft.step(ids, 'c', 1), 'c');
assert.strictEqual(PlanDraft.step(ids, 'a', -1), 'a');
assert.strictEqual(PlanDraft.step(ids, 'zzz', 1), 'a');
assert.strictEqual(PlanDraft.step([], 'a', 1), null);

// live reload waits until the user has been idle
assert.strictEqual(PlanDraft.idleOk(1000, 0, 3000), false);
assert.strictEqual(PlanDraft.idleOk(3000, 0, 3000), true);
assert.strictEqual(PlanDraft.idleOk(10, null, 3000), true);

// a list that starts at the bottom keeps following the newest message until the user scrolls up
assert.strictEqual(PlanDraft.nearBottom(1000, 600, 400, 48), true);
assert.strictEqual(PlanDraft.nearBottom(1000, 560, 400, 48), true);
assert.strictEqual(PlanDraft.nearBottom(1000, 300, 400, 48), false);
assert.strictEqual(PlanDraft.nearBottom(300, 0, 400, 48), true);

assert.strictEqual(PlanDraft.replyLabel(0), 'No replies');
assert.strictEqual(PlanDraft.replyLabel(1), '1 reply');
assert.strictEqual(PlanDraft.replyLabel(4), '4 replies');
assert.strictEqual(PlanDraft.shortcutLabel(true), '⌘↵');
assert.strictEqual(PlanDraft.shortcutLabel(false), 'Ctrl+Enter');

// which key presses send
const key = (o) => Object.assign({ key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, isComposing: false }, o);
assert.strictEqual(PlanDraft.sendKey(key({}), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ shiftKey: true }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true }), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ ctrlKey: true }), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ key: 'a' }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({ isComposing: true }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({}), 'bubble'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true }), 'bubble'), true);
assert.strictEqual(PlanDraft.sendKey(key({ key: 'a', metaKey: true }), 'bubble'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true, isComposing: true }), 'bubble'), false);

// a new reply is scrolled into view only when rows were added and the user was already near the bottom
assert.strictEqual(PlanDraft.shouldReveal(true, 1), true);
assert.strictEqual(PlanDraft.shouldReveal(false, 1), false);
assert.strictEqual(PlanDraft.shouldReveal(true, 0), false);

// partial refresh: which positions keep their DOM node
assert.deepStrictEqual(PlanDraft.planPatch(['a', 'b', 'c'], ['a', 'B', 'c']), { keep: [0, 2], replace: [1], add: [], remove: [] });
assert.deepStrictEqual(PlanDraft.planPatch(['a'], ['a', 'b', 'c']), { keep: [0], replace: [], add: [1, 2], remove: [] });
assert.deepStrictEqual(PlanDraft.planPatch(['a', 'b', 'c'], ['a']), { keep: [0], replace: [], add: [], remove: [1, 2] });
assert.deepStrictEqual(PlanDraft.planPatch([], []), { keep: [], replace: [], add: [], remove: [] });
console.log('ok');
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_drafts_scrolling_labels_and_send_keys_under_node(tmp_path):
    driver = tmp_path / "driver.js"
    driver.write_text(DRIVER, encoding="utf-8")
    r = subprocess.run([NODE, str(driver), str(SKILL / "assets" / "template.html")],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "ok"
