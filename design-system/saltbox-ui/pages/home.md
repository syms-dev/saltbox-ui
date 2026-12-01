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
