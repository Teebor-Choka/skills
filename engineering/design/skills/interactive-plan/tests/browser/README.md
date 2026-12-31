# Browser layout checks

The pytest suite reads the template text and runs its helper script under node. Pixel layout needs a real
browser, so it has its own checks.

1. Serve any plan: `python3 scripts/bridge.py serve --content plan.json`, and open the printed URL.
2. Send one or two messages from the composer, so the list has rows, and open one so its reply box shows.
3. Run `header-metrics.js` in the page: paste it in the browser console, or hand it to your harness's
   "evaluate JavaScript in the page" tool. It prints a JSON string.
4. Pass means `"ok": true`: at a 380px and a 320px side window every header and list control is 28px tall, no
   label wraps, the title is not truncated, and the plan pane and the message list scroll independently.
5. Density and legibility: serve a **scratch** plan (the next script posts 14 messages) and run `compactness.js` the same
   way. Pass means `"pass": true`: with the list at 600px at least 5 collapsed threads are fully visible, and every
   text element is at least 13px with a line height of at least 1.35. Small type is not a way to fit more rows.

Check small-laptop width too (about 1280 by 720) and the narrow overlay (under 1000px wide) by eye, in light and dark.
