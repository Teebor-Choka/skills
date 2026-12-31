// Layout check for the side window, run inside the served page (browser console, or any harness's
// "evaluate JavaScript in the page" tool). It returns a JSON string and does not change the page.
//
// What it asserts, at a side window width of 380px and again at 320px:
//   heights   every control in the header and in the thread list is the same height (28px)
//   wraps     no control label breaks onto a second line
//   truncated the title "Threads" is shown in full
//   scroll    the plan pane and the message list scroll on their own: scrolling one leaves the other alone
//
// The page needs at least one thread (send a message in the composer first).
(async () => {
  const frame = () =>
    new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const root = document.documentElement;
  const out = { widths: {}, scroll: null, ok: true, notes: [] };

  const controls = () =>
    Array.from(
      document.querySelectorAll(
        "#panel .phead > :not(.grow), #panel .composer .btn, #panel .m .btn, #panel .m .pill, #panel .m .link",
      ),
    ).filter((e) => e.offsetParent !== null);

  // Count the visual lines of the label text only (an icon beside the text is not a second line).
  const lines = (el) => {
    const tops = new Set();
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = w.nextNode())) {
      if (!n.nodeValue.trim()) continue;
      const r = document.createRange();
      r.selectNodeContents(n);
      Array.from(r.getClientRects()).forEach((x) =>
        tops.add(Math.round(x.top)),
      );
    }
    return tops.size;
  };

  for (const w of ["380px", "320px"]) {
    root.style.setProperty("--side-w", w);
    await frame();
    const els = controls();
    const heights = Array.from(
      new Set(
        els.map((e) => Math.round(e.getBoundingClientRect().height * 10) / 10),
      ),
    );
    const wraps = els
      .filter((e) => lines(e) > 1)
      .map((e) => (e.textContent || e.id).trim().slice(0, 30));
    const title = document.getElementById("ptitle");
    const truncated = title.scrollWidth > title.clientWidth + 1;
    const res = {
      count: els.length,
      heights,
      wraps,
      truncated,
      panelWidth: Math.round(
        document.getElementById("panel").getBoundingClientRect().width,
      ),
    };
    res.pass =
      els.length > 0 &&
      heights.length === 1 &&
      Math.abs(heights[0] - 28) < 0.6 &&
      wraps.length === 0 &&
      !truncated;
    out.widths[w] = res;
    if (!res.pass) out.ok = false;
  }
  root.style.removeProperty("--side-w");
  await frame();

  // independent scrolling
  const pane = document.getElementById("planpane");
  const list = document.getElementById("msglist");
  const canPane = pane.scrollHeight > pane.clientHeight + 20;
  const canList = list.scrollHeight > list.clientHeight + 20;
  const s = {
    planScrolls: canPane,
    listScrolls: canList,
    pageScrolls:
      document.scrollingElement.scrollHeight >
      document.scrollingElement.clientHeight + 1,
  };
  if (canPane) {
    const l0 = list.scrollTop;
    pane.scrollTop = 120;
    await frame();
    s.planMovedList = list.scrollTop !== l0;
  }
  if (canList) {
    const p0 = pane.scrollTop;
    list.scrollTop = Math.max(0, list.scrollTop - 40);
    await frame();
    s.listMovedPlan = pane.scrollTop !== p0;
  }
  s.pass = !s.pageScrolls && !s.planMovedList && !s.listMovedPlan;
  out.scroll = s;
  if (!s.pass) out.ok = false;
  if (!canList)
    out.notes.push(
      "the message list does not overflow here, so list scrolling was not exercised",
    );
  return JSON.stringify(out);
})();
