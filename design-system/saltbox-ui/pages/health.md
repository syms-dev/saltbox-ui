# Health

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #36.

**Job:** know what is wrong with the server and fix it.

**First on screen:** a "Needs you" list ordered by severity: failing drives, then Doctor findings, then log problems (rule 1).

## Do
- Each issue collapses to title, severity word, and its fix; why and evidence behind "Details" (rules 2, 7).
- One meaning for hiding an issue, explained ("Hide until it changes"), the same on every card (rule 18).
- The menu badge counts exactly what this page lists (rule 9).
- Resources move below the problems, as one summary line with the table behind it (rules 1, 2).
- A restart banner carries its restart button; an empty services card is hidden (rules 11, 13).
- Long values (addresses, paths) wrap at separators in their box (rule 24).

## Added for 1.0
- The menu count is failing drives, open log problems, Doctor findings and a pending
  restart: what this page lists.
