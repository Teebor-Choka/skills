// Density and legibility check for the side window, run inside the served page (browser console, or any
// harness's "evaluate JavaScript in the page" tool). Use a scratch run, not a plan you are working in: it posts
// 14 messages and 3 replies.
//
// It gives the thread list exactly 600px, then asserts:
//   visibleRows  at least 5 collapsed threads are fully visible (a collapsed thread is a two-line preview)
//   fontSize     every text element in the collapsed rows and in an open conversation is at least 13px
//   lineHeight   and its line height is at least 1.35 times its size
// Small type is not the way to fit more rows: the guard fails if either limit is crossed.
(async () => {
  const frame = () =>
    new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const post = (body) =>
    fetch("/event", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ v: 1 }, body)),
    }).then((r) => r.json());
  const ids = [];
  for (let i = 1; i <= 14; i++) {
    const ev = await post({
      kind: "comment",
      anchor: { section: "_page" },
      text:
        "[test] Note " +
        String(i).padStart(2, "0") +
        ": a sample comment that is long enough to need an ellipsis in a preview row.",
    });
    ids.push(ev.id);
    await sleep(40);
  }
  for (const id of ids.slice(2, 5))
    await post({
      kind: "reply",
      to: id,
      text: "[test] A reply that keeps the thread going.",
    });
  await sleep(1500);

  const app = document.getElementById("app");
  const list = document.getElementById("msglist");
  app.style.height =
    app.getBoundingClientRect().height - list.clientHeight + 600 + "px";
  await frame();
  list.scrollTop = list.scrollHeight;
  await frame();

  const box = list.getBoundingClientRect();
  const rows = Array.from(document.querySelectorAll("#msglist .th")).filter(
    (t) => !t.hidden && t.textContent.includes("[test] Note"),
  );
  const visibleRows = rows.filter((t) => {
    const r = t.getBoundingClientRect();
    return r.top >= box.top - 1 && r.bottom <= box.bottom + 1;
  }).length;

  const small = [];
  const check = (el, where) => {
    const cs = getComputedStyle(el);
    const size = parseFloat(cs.fontSize);
    const lh =
      cs.lineHeight === "normal" ? 1.2 : parseFloat(cs.lineHeight) / size;
    if (size < 13 || lh < 1.35)
      small.push(
        where + ": " + size + "px, line height " + Math.round(lh * 100) / 100,
      );
  };
  const first = rows[0];
  ["rt", "when", "chip", "cnt", "lp"].forEach((c) => {
    const el = first.querySelector("." + c);
    if (el && !el.hidden) check(el, "preview ." + c);
  });
  const withReplies = rows.find(
    (t) => t.querySelector(".cnt") && !t.querySelector(".cnt").hidden,
  );
  withReplies.querySelector(".prev").click();
  await sleep(500);
  const open = document.querySelector(".th.sel");
  ["sec", "when"].forEach((c) =>
    check(open.querySelector(".chead ." + c), "conversation ." + c),
  );
  Array.from(open.querySelectorAll(".ah strong, .ah time, .msg")).forEach(
    (el, i) =>
      i < 8 &&
      check(el, "conversation " + el.className + el.tagName.toLowerCase()),
  );
  const rowHeights = rows.map((t) =>
    Math.round(t.getBoundingClientRect().height),
  );

  const out = {
    listHeight: Math.round(box.height),
    threads: rows.length,
    visibleRows,
    collapsedRowHeight: Math.min.apply(
      null,
      rowHeights.filter((h) => h > 0),
    ),
    undersized: small,
  };
  out.pass = rows.length >= 14 && visibleRows >= 5 && small.length === 0;
  app.style.height = "";
  return JSON.stringify(out);
})();
