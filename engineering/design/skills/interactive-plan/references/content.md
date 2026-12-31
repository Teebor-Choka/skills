# Content file format

One JSON file, schema `interactive-plan/content/1`. Start from `assets/content.sample.json`, which uses every block type.
`scripts/lint.py content FILE` checks it, and the bridge runs the same lint on every change and keeps the last
good version if a write fails.

```json
{"schema": "interactive-plan/content/1", "title": "...", "subtitle": "...",
 "status": {"label": "PLAN ONLY", "tone": "warn"},
 "sections": [{"id": "overview", "title": "Overview", "blocks": [ ... ]}]}
```

## Sections

`id` matches `[A-Za-z0-9_.-]{1,64}`, is unique, and never starts with `_` (`_page` means the whole page). Keep ids
stable: threads and the table of contents anchor to them. Rename a title freely; rename an id only when you mean to
orphan its threads.

## Blocks

Every block has `type`, and optionally `heading` and `id`.

| `type`    | Fields                                                                                             |
| --------- | -------------------------------------------------------------------------------------------------- |
| `p`       | `text`                                                                                             |
| `list`    | `items` (strings), `ordered` (boolean)                                                             |
| `callout` | `kind` (`decided` or `open`), `title`, `items`                                                     |
| `cards`   | `items`: `{title, subtitle?, tone?, bullets?}`                                                     |
| `table`   | `columns`, `rows` of `{cells, group?}`, `idColumn?`, `groups?` (`{key: label}`; adds filter chips) |
| `diagram` | `svg` (inline, with a `viewBox`), `label`, `caption`                                               |
| `note`    | `text`, `tone`                                                                                     |

Tones: `t1` blue, `t2` amber, `t3` grey, `ok`, `deny`, `warn`. Use one tone per meaning, in the diagram, the cards
and the tables alike.

## Text

Strings take three marks: `` `code` ``, `**bold**` and `[label](https://url)`. Links must be `https://`. Nothing
else is markup; angle brackets are shown as text.

## Diagrams

Inline `<svg>` with a `viewBox` (attribute names are case sensitive). Allowed elements: `svg g defs marker rect
circle ellipse line polyline polygon path text tspan title desc`. No `script`, `style`, `foreignObject`, `image`,
`use`, `a`, event handlers, `href` or `data:`. Colour comes from classes the template defines: `box t1|t2|t3|core`,
`ln t1|t2|deny|life`, `ahead` (arrowhead), `sm`, `lab`, `deny-t`. Draw the mechanism with labelled arrows; one figure
makes one claim, stated in `caption`.

## Pointers

A thread points at text with a JSON Pointer such as `/sections/0/blocks/2/items/1`. The page puts the pointer on each
rendered node, so a selection maps back to a field and an offset. When you edit a string that carries an anchor,
the page keeps the thread: if the quote still occurs once in the new text it re-anchors there, otherwise the thread
is marked outdated and stays in the list.

## Editing the file

- Write the whole file in one atomic step (write a temp file, rename over it).
- Change only what the user's note asks for, so the page can patch only those blocks.
- Insert or remove a section and the later sections' pointers shift; blocks under a shifted section are re-rendered.
