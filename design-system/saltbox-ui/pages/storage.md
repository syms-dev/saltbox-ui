# Storage

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #36.

**Job:** see how full each drive and pool is.

**First on screen:** drives and pools with free space, fullest first (rule 1).

## Do
- "Disks" lists drives (with health from Health), not mount points (rule 18).
- Percent and sizes come from the same numbers and agree (rule 9).
- An empty Mounts section says what would show and how to add one, or is hidden (rule 11).

## Added for 1.0
- A drive that does not answer reads "Not answering" in words, with its last known figures
  and what to do, and no meter that looks current. Search: "offline device status label" →
  Compact Label Overflow: partly used.
- Percent used is of what can be used, as `df` counts it, so it agrees with the free space.
