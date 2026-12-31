// Density check for the side window, run inside the served page (browser console, or any harness's
// "evaluate JavaScript in the page" tool). Use a scratch run, not a plan you are working in: it posts 12 messages.
//
// It posts 12 whole-page messages of two lines each, then measures the thread list and asserts:
//   avgRootHeight  the average height of a root row (divider included) is under 56px
//   visibleRows    at least twice as many roots fit in the same list height as on the previous layout
//
// BASELINE is what the previous, card-style layout measured with this same script at a 380px side window in a
// 1280x720 browser window (a 1280x549 viewport, so a 368px list): roots averaged 124px and 2 of the 12 fit.
// Update it only if the density target changes.
(async () => {
  const BASELINE = { avgRootHeight: 124, visibleRows: 2 };
  const frame = () =>
    new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const post = (text) =>
    fetch("/event", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        v: 1,
        kind: "comment",
        anchor: { section: "_page" },
        text,
      }),
    });
  for (let i = 1; i <= 12; i++) {
    await post(
      "[test] Message " +
        String(i).padStart(2, "0") +
        ": a sample note, long enough for two lines.",
    );
    await sleep(60);
  }
  await sleep(1500);

  const list = document.getElementById("msglist");
  list.scrollTop = list.scrollHeight;
  await frame();
  const roots = Array.from(document.querySelectorAll("#msglist .th")).filter(
    (t) => t.offsetParent !== null && t.textContent.includes("[test] Message"),
  );
  const heights = roots.map((t) => t.getBoundingClientRect().height);
  const avg = heights.reduce((a, b) => a + b, 0) / Math.max(1, heights.length);
  const box = list.getBoundingClientRect();
  const visible = roots.filter((t) => {
    const r = t.getBoundingClientRect();
    return r.top >= box.top - 1 && r.bottom <= box.bottom + 1;
  }).length;
  const lineCount = (t) => {
    const el = t.querySelector(".mt");
    const tops = new Set();
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = w.nextNode())) {
      const r = document.createRange();
      r.selectNodeContents(n);
      Array.from(r.getClientRects()).forEach((x) =>
        tops.add(Math.round(x.top)),
      );
    }
    return tops.size;
  };
  const lines = Array.from(new Set(roots.map(lineCount)));
  const out = {
    messages: roots.length,
    linesPerMessage: lines,
    avgRootHeight: Math.round(avg * 10) / 10,
    visibleRows: visible,
    listHeight: Math.round(box.height),
    baseline: BASELINE,
  };
  out.pass =
    roots.length === 12 &&
    lines.length === 1 &&
    lines[0] === 2 &&
    avg < 56 &&
    visible >= BASELINE.visibleRows * 2;
  out.notes = [];
  if (lines.length !== 1 || lines[0] !== 2)
    out.notes.push(
      "messages did not all wrap to exactly two lines; adjust the sample text length",
    );
  return JSON.stringify(out);
})();
