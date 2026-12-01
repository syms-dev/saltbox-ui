# Config files

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #38.

**Job:** edit Saltbox's settings safely.

**First on screen:** which file is open and whether it has errors (rule 1).

## Do
- On a phone the file is chosen from a list that shows the open file's name and description (rules 4, 26).
- Errors link to their file and line; the message says the cause and the fix (rule 22).
- A file that doesn't exist yet says "Not created yet · Create from template", not an error (rule 18).
- Fields at 16 px so phones don't zoom (QR `readable-font-size`).
