# Library (overview, 4K copies, Anime, Quality profiles, Seeding, Disc images)

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #37.

**Job:** decide how films and shows are fetched, kept and seeded.

**First on screen:** the five jobs, each with its status line (done in 0.5.4).

## Do
- One sub-page header for all five pages (rule 6).
- Quality profiles: checkbox rows 44 px, actions shown when they apply, profile names in "In use" match the options (rules 23, 18).
- Seeding: a switch per limit, its number enabled only when on, with helper text (rules 19, 23).
- Disc images: same title as the overview; when it was checked and "Check again" (rule 8).

## Anime (1.1)
Searches run for this page (`--domain ux`): "multi step setup progress" and "long running
task progress feedback" (both: Progress Indicators, Medium), "bulk action list
confirmation" (Bulk Actions, Low; Confirmation Messages, Medium), "empty state guidance"
(Empty States, Medium; Touch Target Size, High). "toggle switch immediate effect" gave
only Active States, so the switch follows rule 19. `--stack react`: stable ids as keys.

- Same shape as 4K copies, so it is learnt once: step tracker, then connections, then the list.
- One main button at a time: the current setup step, then "Move all".
- A move shows done of total, the show moving now and the time left; what it waits for or
  why it failed is written above the list, never only in a toast.
- "Move new anime by itself" takes effect at once, so it asks first when that moves shows now.
- Each show says why it counts as anime; a search finds the ones that aren't marked.
- An empty list says that nothing is left and where to add new anime.
