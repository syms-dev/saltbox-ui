# Home

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #33.

**Job:** see at a glance whether the server is fine, and fix the worst thing in one tap.

**First on screen:** a system health line, then the problems that need you, most severe first (rule 1, Style: Real-Time Monitoring).

## Do
- Problems list shows the most severe few, one line each, then "Show N more" (rules 1, 2).
- Only the top problem's fix is a filled button (rule 13); a failing drive outranks updates.
- Updates are one row, "6 updates available · Review", linking to Updates; not three places (rules 9, 18).
- Stat tiles share one structure (label, value, meter or sub-line), tabular figures (rules 6, 27).
- Apps: status only when not running; tiles do one thing each (open the app's page), "Open ↗" separate (rules 10, 18).
- Media cards show when they were read and a stale state (rule 8).
- Empty sections (Recent activity with nothing in it) are hidden (rule 11).

## Done (0.5.8)

Measured with `web/scripts/ux-audit.cjs`, dark theme (light matches):

| View | Screens long, before → after | Filled buttons, before → after |
| --- | --- | --- |
| Phone (Pixel 7) | 5.3 → 2.5 | 6 → 1 |
| Phone, 375 px | 7.0 → 3.4 | 6 → 1 |
| Phone, landscape | 6.8 → 4.5 | 6 → 1 |
| Desktop, 1440 px | 1.9 → 1.1 | 6 → 1 |

axe-core 0, text under 12 px 0, controls under 44 px 0, no sideways scrolling, no
console errors, on every page and view. At 200 % text size on a phone, with reduced
motion, Home has no sideways scrolling and nothing cut off.

How each "Do" above was met:

- The hero says how many problems need you, or "Everything is running", and when Home
  last heard from the server; after 45 s without an update it says so instead.
- Problems: the three most severe, then "Show N more"; one main button (the top
  problem's fix); details longer than two lines end in an ellipsis only when the
  action opens the page with the full text. "How to fix" everywhere.
- Updates: one row, "6 updates available: 4 apps, Saltbox, Saltbox UI", and "Review
  updates". Hidden until the apps list has loaded, so the count never changes after
  it appears.
- Stat tiles: label with a chevron (they open their page), value, meter, one sub-line.
- Media cards: a note when they stopped refreshing.
- Launcher: only apps with a web page (the others are on Apps), each tile opens the
  app (↗); a status only when the app isn't running fine; names wrap instead of being
  cut off ("Plex Media Server").
- Recent activity is hidden when there is none.

Skill searches for this page (`--domain ux -n 2`), with what came back:

| Query | Top results | Used |
| --- | --- | --- |
| dashboard alert list prioritize; retry: alert list show more | Map Text Alternative; Breadcrumbs, Loading States | no: off-topic |
| update count summary | Focusable Error Summary, **Content Jumping** (High) | Content Jumping: the updates row waits for the apps list |
| stale data timestamp; retry: last updated indicator | Bulk Actions, Auto-Play Video; Focus States | no: off-topic |
| app launcher grid tiles; retry: icon grid launcher | Map Attribution, Vector Tiles; nothing | no: off-topic |

Where nothing matched, the decisions follow `quick-reference.md` (`primary-action`,
`progressive-disclosure`, `content-priority`, `truncation-strategy`) and the Real-Time
Monitoring style (freshness, critical alerts first). Also applied from earlier searches
(design-rules.md): "Essential Text Truncation" (Critical), "Contextual Live Badge
Updates" (High).

## Added for 1.0
- A drive that stopped answering comes first: apps that look broken are often waiting for it.
- After 8 seconds "Loading" says it is taking longer than usual, and a request is given up
  after 90 (search: "loading taking long feedback" → **Loading Indicators**, High).
- A refresh that fails keeps the page as it was. Search: "error keeps stale content" →
  Error Messages, Error Placement: off-topic; from `quick-reference.md` instead.
- At 200 % text, Search stays whole and the tiles go one below the other (search: "text
  resize 200% clipped" → **Text Reflow and Spacing**, Critical).
- The menu's Health count is now what Health lists; apps that are down count on Apps
  (search: "live badge count screen reader" → **Contextual Live Badge Updates**, High).
