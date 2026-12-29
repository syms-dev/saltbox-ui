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

## Add a drive (1.2)
Searches (`--domain ux`): "destructive action confirmation" → Confirmation Dialogs (High);
"multi step form progress" → Progress Indicators (Medium). "irreversible action typed
confirmation" and "selection list single choice cards" matched nothing specific, so typing
the serial number and the radio cards are our own choice.

- A page of its own (`/storage/add`), reached from Disks. Two numbered choices, one button.
- The dialog names the drive (model, size, end of serial, path) and what is erased. With
  anything on it, the end of the serial number is typed first; Enter lands on Cancel.
- Drives in use are listed with the reason, never as disabled choices.
- One unused drive is chosen already; with several, none is.
- Fast drives show only when there is one; a job already there says "Here", with a tick.

## Replace a drive (1.3)
Searches (`--domain ux`): "progress bar determinate" → Progress Indicators (Medium);
"destructive action confirmation" → Confirmation Dialogs (High); "resume interrupted process
status" → Submit Feedback (High). "long running background task" and "before after comparison
choice" matched nothing relevant, so the notes on leaving the page and the two numbered
choices are our own.

- A page of its own (`/storage/replace`): two numbered choices, one button. A drive Scrutiny
  says is failing is chosen already.
- While it runs, the same step tracker as 4K and Anime, a bar with bytes and time left, and
  a line saying the page can be closed. One main button at a time: only what is due next.
- Two dialogs, because two things are lost at different times: what is on the new drive, then
  whatever is playing.
- Storage shows one line about it until the old drive is out.
