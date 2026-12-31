"""Template UX rules and draft safety.

The structural tests read the template text. The behaviour test runs the template's own
`plan-draft` script under node (skipped when node is not installed) against a fake storage and
fake key events, including a "reload" that builds a second instance on the same storage.
Pixel-level layout (control heights, wrapping, independent scrolling) is measured in a real browser
with tests/browser/header-metrics.js; see tests/browser/README.md.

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


def fn(name, end):
    """Source of one function: from `function name` up to the next `function end`."""
    return TEMPLATE.split(f"function {name}", 1)[1].split(f"function {end}", 1)[0]


def css(selector):
    """The declaration block of the first rule that starts with `selector {`."""
    m = re.search(r"(?:^|[}\n])\s*" + re.escape(selector) + r" \{([^}]*)\}", TEMPLATE)   # a rule that starts with this selector
    assert m, f"no CSS rule for {selector}"
    return m.group(1)


# ---- layout: a plan pane and a docked side window, each scrolling on its own ------------------------

def test_the_file_is_kept_as_written_by_the_formatter():
    assert "<!-- prettier-ignore -->" in TEMPLATE.split("<html", 1)[0]


def test_side_window_is_docked_beside_the_plan_not_floating():
    assert STATIC.count("<aside") == 1 and SIDE
    assert re.search(r'<div class="app" id="app">\s*<div class="planpane" id="planpane">', STATIC)
    assert re.search(r"</div>\s*<aside class=\"side\" id=\"panel\"", STATIC)       # side window follows the plan pane
    assert "grid-template-columns: minmax(0, 1fr) var(--side-w)" in css(".app")
    assert "--side-w: 380px" in css(":root")
    assert "height: 100vh" in css(".app") or "height: 100dvh" in css(".app")
    assert "position: fixed" not in css(".side").replace("@media", "")           # the wide layout is not an overlay


def test_plan_and_threads_scroll_independently():
    assert "overflow: hidden" in css("html, body")          # the page itself never scrolls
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
    assert "flex: none" in css(".composer")                  # pinned: never shrinks, never scrolls with the list


def test_list_sticks_to_the_newest_unless_the_user_scrolled_up():
    assert "PlanDraft.nearBottom" in TEMPLATE
    assert "scrollTop = " in TEMPLATE and "scrollHeight" in TEMPLATE
    assert 'id="jumpl"' in SIDE and "Jump to latest" in TEMPLATE


def test_no_thread_page_and_no_replies_link():
    for gone in ('id="threadview"', 'id="pback"', 'id="jumpt"', "openThread", "closeThread", "replyLabel(replies)", "'link replies'"):
        assert gone not in TEMPLATE, gone


# ---- Teams-style conversation list ----------------------------------------------------------------

def test_avatars_are_rounded_squares_not_circles():
    rule = css(".av")
    assert re.search(r"border-radius: \d+px", rule) and "50%" not in rule
    assert re.search(r"\.av\.user \{[^}]*background", TEMPLATE) and re.search(r"\.av\.agent \{[^}]*background", TEMPLATE)
    user_bg = re.search(r"\.av\.user \{[^}]*background: ([^;]+);", TEMPLATE).group(1)
    agent_bg = re.search(r"\.av\.agent \{[^}]*background: ([^;]+);", TEMPLATE).group(1)
    assert user_bg != agent_bg


def test_rows_are_compact_irc_style_not_cards():
    side = css(".side")
    assert "font-size: 13px" in side and "line-height: 1.35" in side
    row = css(".m")
    assert re.search(r"padding: [234]px \d+px", row)                     # 2 to 4px row padding
    for bubbly in ("border", "box-shadow", "background", "grid-template-columns"):
        assert bubbly not in row, bubbly                                   # no card, bubble or column grid per message
    assert "display: block" in row
    assert "width: 20px" in css(".av") and "height: 20px" in css(".av")
    assert "width: 16px" in css(".rep .av") and "height: 16px" in css(".rep .av")
    hair = css(".th + .th")
    assert "border-top: 1px solid" in hair                                 # a hairline between roots only
    assert "border" not in css(".m.rep")


def test_author_and_time_sit_on_the_same_line_as_the_text_start():
    body = fn("newCard", "syncRail")
    assert body.index("avatar(") < body.index("'mh'") < body.index("'mt'")
    for rule in (".mh", ".mt"):
        assert "display: inline" in css(rule), rule                        # inline flow: the text starts on the name line


def test_anchor_quote_is_one_line_with_ellipsis_and_the_full_text_on_hover():
    q = css(".m .q")
    assert "white-space: nowrap" in q and "text-overflow: ellipsis" in q and "overflow: hidden" in q
    body = fn("updateCard", "newCard")
    assert "q.title = " in body                                              # full text in the tooltip


def test_badges_are_tiny_text_tags_not_pills():
    tag = css(".tag")
    assert "border" not in tag and re.search(r"font-size: 1[01]px", tag)
    body = fn("newCard", "syncRail")
    assert "'tag " in body or '"tag ' in body
    assert "pill" not in body                                                # no pill inside a message row


def test_selected_root_has_a_thin_outline_with_a_small_radius_and_a_chevron():
    assert 'class="chev"' in TEMPLATE or "'chev'" in TEMPLATE
    sel = css(".th.sel > .m.root")
    assert "border: 1px solid" in sel and "border-radius: 4px" in sel
    assert "classList.toggle('sel'" in fn("updateCard", "newCard")


def test_replies_are_listed_inline_under_the_selected_root_indented_and_smaller():
    body = fn("updateCard", "newCard")
    assert "msgNode(" in body and ".reps" in body
    assert "margin-left" in css(".m.rep")
    assert "width: 16px" in css(".rep .av")


def test_reply_composer_sits_directly_under_the_last_reply():
    wrapper = fn("newCard", "syncRail")
    assert wrapper.index("'reps'") < wrapper.index("return el")            # replies container inside the thread wrapper
    place = fn("placeReplyForm", "selectThread")
    assert "appendChild(replyform)" in place                                # last child: after every reply row
    assert "rhold.appendChild(replyform)" in place                          # back to the holder when nothing is selected
    assert re.search(r'<div class="rhold" id="rhold"[^>]*hidden[^>]*>\s*<form class="rform" id="replyform"', STATIC)


def test_clicking_a_root_selects_it_and_opens_its_reply_composer():
    body = fn("newCard", "syncRail")
    assert "selectThread(t.id, true)" in body
    sel = fn("selectThread", "deselectThread")
    assert "placeReplyForm()" in sel and "rq.value = draft.get('reply:' + id)" in sel
    assert "rq.focus(" in sel


def test_unread_marker_stays_on_the_root_and_resolve_moves_next_to_send():
    body = fn("newCard", "syncRail")
    assert "'unread'" in body
    assert "PlanDraft.unread" in TEMPLATE
    assert "· new" in TEMPLATE or "\\u00b7 new" in TEMPLATE
    assert "link resolve" not in TEMPLATE and "'resolve'" not in body      # no Resolve link on the root any more


def test_resolve_is_a_28px_button_on_the_same_row_as_send_in_the_reply_composer():
    row = re.search(r'<form class="rform" id="replyform">.*?</form>', STATIC, re.S).group(0)
    assert re.search(r'id="rresolve"[^>]*>Resolve<', row)
    assert row.index('id="rresolve"') < row.index('type="submit"')
    assert 'class="btn' in row.split('id="rresolve"')[0].rsplit("<button", 1)[1]    # a .btn, so the shared 28px height
    handler = TEMPLATE.split("$('rresolve').addEventListener('click'", 1)[1].split("});", 1)[0]
    assert "kind: 'resolve'" in handler and "selId" in handler


def test_resolving_the_open_thread_closes_it_unless_resolved_threads_are_shown():
    handler = TEMPLATE.split("$('rresolve').addEventListener('click'", 1)[1].split("});", 1)[0]
    assert "deselectThread()" in handler and "showResolved" in handler


def test_selection_comments_and_suggestions_are_rows_with_an_anchor_quote():
    body = fn("newCard", "syncRail")
    assert "blockquote" in body and "goTo(" in body and "sgNode()" in body


def test_cards_are_updated_in_place_never_rebuilt():
    assert "function updateCard" in TEMPLATE and "function newCard" in TEMPLATE
    assert "cards[t.id] = newCard(t)" in TEMPLATE


def test_thread_anchor_excerpt_scrolls_to_the_text():
    assert "function goTo" in TEMPLATE and "scrollIntoView" in TEMPLATE


# ---- the header and every control share one size ---------------------------------------------------

def test_one_shared_control_height_of_28px():
    assert "--ctl: 28px" in css(":root")
    for sel in (".btn", ".pill", ".phead h2"):
        assert "var(--ctl)" in css(sel), sel
    assert "white-space: nowrap" in css(".btn") and "white-space: nowrap" in css(".pill")


def test_header_wraps_to_a_second_row_instead_of_squeezing():
    head = css(".phead")
    assert "display: flex" in head and "flex-wrap: wrap" in head
    assert "flex: none" in css(".phead > *") or "flex: 0 0 auto" in css(".phead > *")
    assert "overflow: hidden" not in css(".phead h2") and "text-overflow" not in css(".phead h2")   # the title is never truncated


def test_header_is_a_single_row_about_32px():
    head = css(".phead")
    assert re.search(r"padding: 2px \d+px", head)          # 28px controls + 2px above and below
    assert "min-height: 32px" in head


def test_composers_are_compact_two_line_boxes_with_send_inline():
    comp = css(".composer")
    assert re.search(r"padding: [3-6]px \d+px", comp)
    assert 'rows="2"' in re.search(r'<textarea id="q"[^>]*>', STATIC).group(0)
    assert 'rows="2"' in re.search(r'<textarea id="rq"[^>]*>', STATIC).group(0)
    assert re.search(r"min-height: (3\d|40)px", css(".composer textarea"))


def test_header_labels_are_short():
    head = SIDE.split('id="msglist"', 1)[0]
    assert re.search(r'id="ptitle">Threads<', head)
    assert 'id="railcount"' in head and 'id="showres"' in head and 'id="railtoggle"' in head
    assert "'Resolved (' +" in TEMPLATE
    assert not re.search(r"""['">]Resolved: """, TEMPLATE)    # the old long label, "Resolved: hidden (1)"
    assert "icon-eye" in TEMPLATE                             # the resolved toggle shows its state as an icon


def test_browser_measurement_scripts_ship_with_the_tests():
    script = (HERE / "browser" / "header-metrics.js").read_text(encoding="utf-8")
    assert "--side-w" in script and "320px" in script and "380px" in script
    assert "wraps" in script and "heights" in script
    dense = (HERE / "browser" / "compactness.js").read_text(encoding="utf-8")
    assert "12" in dense and "avg < 56" in dense and "BASELINE" in dense and "visibleRows" in dense
    assert (HERE / "browser" / "README.md").exists()


# ---- new replies appear in the open thread without clicking -----------------------------------------

def test_replies_to_the_open_thread_are_appended_at_once_and_other_threads_only_get_a_marker():
    body = fn("updateCard", "newCard")
    assert "for (var i = have + 1" in body and "msgNode(t.messages[i])" in body  # open thread: rows added as they arrive
    assert "isUnread && !isSel" in body                                           # a closed thread shows only the marker
    assert "markSeen" in fn("syncRail", "lastTs")                                 # the open thread counts as read


def test_a_new_reply_is_scrolled_into_view_only_when_the_user_is_near_the_bottom():
    rail = fn("syncRail", "lastTs")
    assert "PlanDraft.shouldReveal(" in rail and "scrollIntoView" in rail
    assert "wasNear" in rail
    assert "return added" in fn("updateCard", "newCard")                           # updateCard reports how many rows it added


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
    assert "isComposing" in TEMPLATE        # never send mid-way through an IME composition


# ---- composer behaviour ---------------------------------------------------------------------------

def test_static_textareas_are_the_two_composers_and_the_selection_bubble():
    assert re.findall(r"<textarea[^>]*id=\"(\w+)\"", STATIC) == ["q", "rq", "ctext"]
    assert re.findall(r"<textarea[^>]*id=\"(\w+)\"", SIDE) == ["q", "rq"]
    assert "askfab" not in TEMPLATE
    assert not re.findall(r'<input[^>]*type="text"', TEMPLATE)


def test_composer_message_becomes_a_whole_page_thread_and_keeps_focus():
    body = TEMPLATE.split("askform.addEventListener('submit'", 1)[1].split("});", 1)[0]
    assert "anchor: { section: '_page' }" in body and "kind: 'comment'" in body
    assert "draft.clear('ask')" in body
    assert "q.focus()" in body and body.count(".focus(") == 1   # focus stays in the composer


def test_thread_reply_sends_a_reply_and_keeps_focus():
    body = TEMPLATE.split("replyform.addEventListener('submit'", 1)[1].split("});", 1)[0]
    assert "kind: 'reply'" in body and "to: id" in body
    assert "draft.clear('reply:' + id)" in body
    assert "rq.focus()" in body and body.count(".focus(") == 1


def test_agent_replies_never_move_focus_or_the_reply_form():
    """Syncing cards adds reply rows before the form. It never calls focus() or moves the form."""
    for start, end in (("updateCard", "newCard"), ("syncRail", "lastTs")):
        part = fn(start, end)
        assert ".focus(" not in part, start
        assert "placeReplyForm" not in part, start
        assert "textContent = ''" not in part, start
    assert "insertBefore(" in fn("updateCard", "newCard") or "appendChild(" in fn("updateCard", "newCard")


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
    assert "IDLE_MS" in TEMPLATE
    assert "idleOk" in TEMPLATE


def test_token_leaves_the_address_bar_and_the_page_works_without_it():
    """The bridge sets a cookie on the first visit, so a bare reload or a new tab carries no token."""
    assert "history.replaceState" in TEMPLATE
    assert "sessionStorage" not in TEMPLATE                       # the cookie is the only memory of it
    assert "if (TOKEN)" in TEMPLATE                               # token header and ?t= are optional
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
    assert TEMPLATE.count("location.reload()") == 1          # the template-change fallback only


def test_unchanged_blocks_keep_their_dom_nodes():
    body = fn("patchDoc", "flashChanged")
    assert "blockSig(" in body and "PlanDraft.planPatch" in body
    assert "replaceWith" in body


def test_changed_blocks_flash_and_reduced_motion_is_respected():
    assert "function flashChanged" in TEMPLATE and "'changed'" in TEMPLATE
    assert re.search(r"\.changed \{", TEMPLATE)
    assert re.search(r"prefers-reduced-motion: reduce\) \{[^}]*\.changed", TEMPLATE)


def test_anchors_that_lost_their_text_are_marked_outdated_not_dropped():
    assert "outdated" in TEMPLATE
    body = fn("buildMarks", "diagram")
    assert "detached[t.id] = true" in body


def test_template_fallback_saves_and_restores_scroll_and_panel_state():
    body = fn("applyTemplate", "connect")
    assert "scrollTop" in body and "setUi" in body
    assert "ui.scroll" in TEMPLATE


def test_doc_patch_waits_while_the_user_holds_a_selection():
    assert "function docBusy" in TEMPLATE
    assert "getSelection" in fn("docBusy", "marksSig")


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
a.setUi({ mode: 'suggesting', pending: { kind: 'comment', anchor: { section: 'tiers' } }, showResolved: true, thread: 'e3' });
let b = PlanDraft(store, 'k');                   // the "reloaded" page
assert.strictEqual(b.get('ask'), 'why a gateway?');
assert.strictEqual(b.get('reply:e3'), 'half a sentence');
assert.strictEqual(b.get('reply:e9'), 'another thread draft');
assert.strictEqual(b.get('new'), 'a comment in progress');
assert.strictEqual(b.ui().mode, 'suggesting');
assert.strictEqual(b.ui().thread, 'e3');
assert.deepStrictEqual(b.ui().pending, { kind: 'comment', anchor: { section: 'tiers' } });
assert.strictEqual(b.ui().showResolved, true);

// sending clears one draft and leaves the others
b.clear('ask');
assert.strictEqual(PlanDraft(store, 'k').get('ask'), '');
assert.strictEqual(PlanDraft(store, 'k').get('reply:e3'), 'half a sentence');
b.set('reply:e3', ''); b.set('reply:e9', '');
assert.deepStrictEqual(PlanDraft(store, 'k').names().sort(), ['new']);

// a different key is a different page
assert.strictEqual(PlanDraft(store, 'other').get('new'), '');

// storage that throws never breaks the page
const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); }, removeItem() { throw new Error('denied'); } };
const c = PlanDraft(broken, 'k');
c.set('ask', 'x'); c.set('gone', 'y'); c.clear('gone'); c.setUi({ mode: 'editing' });
assert.strictEqual(c.get('ask'), 'x');          // kept in memory for this load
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
const th = { id: 'e1', messages: [{ author: 'user' }, { author: 'agent' }] };
assert.strictEqual(PlanDraft.unread(th, {}), true);
assert.strictEqual(PlanDraft.unread(th, undefined), true);
assert.strictEqual(PlanDraft.unread(th, { e1: 2 }), false);
assert.strictEqual(PlanDraft.unread({ id: 'e2', messages: [{ author: 'user' }] }, {}), false);
assert.strictEqual(PlanDraft.unread({ id: 'e3', messages: [] }, {}), false);

// live reload waits until the user has been idle
assert.strictEqual(PlanDraft.idleOk(1000, 0, 3000), false);
assert.strictEqual(PlanDraft.idleOk(3000, 0, 3000), true);
assert.strictEqual(PlanDraft.idleOk(10, null, 3000), true);

// a list that starts at the bottom keeps following the newest message until the user scrolls up
assert.strictEqual(PlanDraft.nearBottom(1000, 600, 400, 48), true);     // exactly at the bottom
assert.strictEqual(PlanDraft.nearBottom(1000, 560, 400, 48), true);     // within the slack
assert.strictEqual(PlanDraft.nearBottom(1000, 300, 400, 48), false);    // scrolled up
assert.strictEqual(PlanDraft.nearBottom(300, 0, 400, 48), true);        // short list, nothing to scroll

// the reply count text on a root
assert.strictEqual(PlanDraft.replyLabel(0), 'No replies');
assert.strictEqual(PlanDraft.replyLabel(1), '1 reply');
assert.strictEqual(PlanDraft.replyLabel(4), '4 replies');

// the shortcut label follows the platform
assert.strictEqual(PlanDraft.shortcutLabel(true), '⌘↵');
assert.strictEqual(PlanDraft.shortcutLabel(false), 'Ctrl+Enter');

// which key presses send. chat: Enter, or Cmd/Ctrl+Enter; Shift+Enter is a newline.
// bubble (multi-line): only Cmd/Ctrl+Enter sends and Enter adds a line.
const key = (o) => Object.assign({ key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, isComposing: false }, o);
assert.strictEqual(PlanDraft.sendKey(key({}), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ shiftKey: true }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true }), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ ctrlKey: true }), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true, shiftKey: true }), 'chat'), true);
assert.strictEqual(PlanDraft.sendKey(key({ key: 'a' }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({ isComposing: true }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true, isComposing: true }), 'chat'), false);
assert.strictEqual(PlanDraft.sendKey(key({}), 'bubble'), false);
assert.strictEqual(PlanDraft.sendKey(key({ shiftKey: true }), 'bubble'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true }), 'bubble'), true);
assert.strictEqual(PlanDraft.sendKey(key({ ctrlKey: true }), 'bubble'), true);
assert.strictEqual(PlanDraft.sendKey(key({ key: 'a', metaKey: true }), 'bubble'), false);
assert.strictEqual(PlanDraft.sendKey(key({ metaKey: true, isComposing: true }), 'bubble'), false);

// a new reply is scrolled into view only when rows were added and the user was already near the bottom
assert.strictEqual(PlanDraft.shouldReveal(true, 1), true);
assert.strictEqual(PlanDraft.shouldReveal(true, 3), true);
assert.strictEqual(PlanDraft.shouldReveal(false, 1), false);
assert.strictEqual(PlanDraft.shouldReveal(true, 0), false);
assert.strictEqual(PlanDraft.shouldReveal(false, 0), false);

// partial refresh: which positions keep their DOM node and which are replaced, added or removed
assert.deepStrictEqual(PlanDraft.planPatch(['a', 'b', 'c'], ['a', 'B', 'c']), { keep: [0, 2], replace: [1], add: [], remove: [] });
assert.deepStrictEqual(PlanDraft.planPatch(['a'], ['a', 'b', 'c']), { keep: [0], replace: [], add: [1, 2], remove: [] });
assert.deepStrictEqual(PlanDraft.planPatch(['a', 'b', 'c'], ['a']), { keep: [0], replace: [], add: [], remove: [1, 2] });
assert.deepStrictEqual(PlanDraft.planPatch([], []), { keep: [], replace: [], add: [], remove: [] });
assert.deepStrictEqual(PlanDraft.planPatch(['a', 'b'], ['a', 'b']), { keep: [0, 1], replace: [], add: [], remove: [] });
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
