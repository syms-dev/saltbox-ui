# Design rules

Every page follows these. They come from the UI/UX Pro Max skill, run in full: its
design system (saved in [`design-system/saltbox-ui/MASTER.md`](../../design-system/saltbox-ui/MASTER.md),
with what was adopted and rejected at the top), one search of its guideline database
per problem the [audit](audit.md) found, its React guidance, and its Pre-Delivery
Checklist. Each rule names its source:

- **QR `id`**: a rule in the skill's `references/quick-reference.md`;
- **UX DB "Issue"**: an entry its search tool returned (`--domain ux`), with severity;
- **Style**: the Real-Time Monitoring style (`--domain style`) or the design system;
- **Own**: no match in the skill after the search and one narrower retry, so the rule
  is this project's and says so.

A page change is measured before and after with `web/scripts/ux-audit.cjs` (phone,
375 px phone, phone landscape, desktop; light and dark) and checked against the
checklist at the end.

## Measured on every page

| Rule | Limit | Source |
| --- | --- | --- |
| Touch targets on touch screens | 44 × 44 px, 8 px apart | QR `touch-target-size`, `touch-spacing` |
| Body text on a phone; form fields | 16 px (smaller fields make iPhones zoom in) | QR `readable-font-size` |
| Any text | 12 px at least | skill priority table ("Text < 12px body" anti-pattern) |
| Text contrast, both themes, measured separately | 4.5:1 (3:1 large text and non-text) | QR `color-contrast`; Pre-Delivery Checklist |
| Main (filled) buttons on one screen | 1 | QR `primary-action` (UX DB had no match, retried) |
| Headings | sequential, none skipped | QR `heading-hierarchy`; UX DB "Heading Hierarchy" (Medium) |
| Icon-only controls | an accessible name | QR `aria-labels` |
| Sideways scrolling on a phone | none | QR `horizontal-scroll` |
| axe-core serious or critical violations | 0 | Own (tooling for the accessibility rules above) |

## Structure and navigation

1. **What needs action comes first; critical alerts are prominent; a system health
   overview leads.** (Style: Real-Time Monitoring; QR `content-priority`,
   `visual-hierarchy`)
2. **Reveal complex options progressively**: one line per item, the explanation behind
   "Details", "How it works" or the item's own page. (QR `progressive-disclosure`; the
   UX DB search for it returned nothing, retried)
3. **Every key screen and sub-view has its own URL**; back behaves predictably and keeps
   scroll and state. (QR `deep-linking`, `back-behavior`; UX DB "Deep Linking" (Medium),
   "Back Button" (High))
4. **Bottom bar at most 5 items, labelled; the current place highlighted; primary and
   secondary navigation clearly separate.** (QR `bottom-nav-limit`, `nav-state-active`,
   `nav-hierarchy`; UX DB "Active State" (Medium))
5. **Content is never hidden behind the fixed bars.** (UX DB "Sticky Navigation"
   (Medium); Pre-Delivery Checklist, Layout)
6. **Group with whitespace, not boxes inside boxes**; a 4/8 px spacing rhythm.
   (QR `whitespace-balance`, `spacing-scale`; design system density 7)

## Status and live data

7. **Colour is never the only signal**: a word or an icon goes with it. Red broken,
   amber needs a look, green fine. (QR `color-not-only`; UX DB "Color Only" (High);
   Style: alert colours critical / warning / normal)
8. **Live data says when it was read and shows when it is stale**; auto-refresh is
   indicated and a lost connection is shown. (Style: Real-Time Monitoring checklist;
   design system pattern. The UX DB had no match for a freshness query, retried)
9. **Counts are one atomic, contextual message**, "6 updates available", never a bare
   number or dot, and a badge counts exactly what its page lists. (UX DB "Contextual
   Live Badge Updates" (High))
10. **Pills and chips are clickable only when they do something**; status chips are
    text. Chip rows wrap, or use an operable "+n" for the rest, never a clipped row.
    (UX DB "Compact Label Semantics" (High), "Chip Collection Reflow" (High))
11. **Empty states say what will appear and offer the next step**; an empty section on
    a dashboard is hidden or one line. (QR `empty-states`; UX DB "Empty States" (Medium))
12. **Loading keeps the layout and says what it is waiting for**; nothing jumps when data
    arrives. (QR `loading-states`; UX DB "Loading Indicators" (High), "Content Jumping"
    (High))

## Actions

13. **One main action per screen**; the rest visually subordinate. (QR `primary-action`)
14. **Destructive actions are separated from the main row, shown in danger colour, and
    confirmed**; the confirmation says what goes. (QR `destructive-emphasis`,
    `destructive-nav-separation`, `confirmation-dialogs`; UX DB "Confirmation Dialogs"
    (High))
15. **When actions don't fit, an overflow menu, not cramming.** (QR `overflow-menu`)
16. **Every action confirms what happened**: a brief success message, never silent.
    (UX DB "Confirmation Messages" (Medium))
17. **Dialogs take focus, keep Tab inside, close on Escape, and return focus** to the
    control that opened them. (UX DB "Modal Dialog Focus" (High))
18. **Labels say what happens**, by outcome, and one action has one name everywhere.
    (Own: the UX DB searches for button labelling returned form rules, retried)

## Forms

19. **Every field has a visible label**; a placeholder is never the label. (QR
    `input-labels`, `form-labels`; UX DB "Form Labels" (High))
20. **Save stays enabled**: pressing it shows what needs fixing; it is disabled only
    while saving, with a spinner, and can't save twice. (UX DB "Submit Button Not
    Pre-Disabled" (Medium))
21. **Saving shows progress, then success or the error.** (QR `submit-feedback`; UX DB
    "Submit Feedback" (High))
22. **Validate a field when you leave it**; errors say the cause and the fix, sit at the
    field, and a form with several errors also gets a linked summary that takes focus.
    (QR `inline-validation`, `error-clarity`; UX DB "Inline Validation" (Medium),
    "Focusable Error Summary" (High))
23. **Disabled controls look disabled and do nothing**; state changes are distinct but
    on-style. (QR `disabled-states`, `state-clarity`)

## Content

24. **Wrap rather than truncate essential text**; when truncating, an ellipsis and a way
    to the full text, never hover-only. (QR `truncation-strategy`; UX DB "Essential Text
    Truncation" (Critical), "Compact Label Overflow" (High))
25. **Readable line length**: 35–60 characters on a phone, 60–75 on a desktop.
    (QR `line-length-control`; UX DB "Line Length" (Medium))
26. **Wide tables become cards on a phone**, or scroll in their own box. (UX DB "Table
    Handling" (Medium))
27. **Tabular figures for numbers that change** (speeds, sizes, times). (QR
    `number-tabular`)
28. **Links inside text are underlined.** (QR `color-not-only`; axe-core
    `link-in-text-block`)

## React

From `--stack react`: clean up every timer and subscription in an effect; list every
value an effect uses in its dependencies; derive values during render instead of
copying them into state or syncing them with effects; stable keys for lists, never the
index for a list that changes; lazy `useState(() => …)` for costly initial values;
tests query by role and label (Testing Library), not test ids. (All High or Medium.)

## Pre-Delivery Checklist

From the skill's `references/pro-rules.md` (written for native apps; the items that
apply to a web app used on a phone):

- [ ] Searches run only for what the page has; `quick-reference.md` §1–3 reviewed last
- [ ] Tested at 375 px and in landscape, and on a desktop
- [ ] Reduced motion on: nothing breaks; larger text: nothing truncates
- [ ] Dark mode contrast checked on its own, not assumed from light
- [ ] Touch targets 44 px; nothing hidden behind the top bar or the bottom bar
- [ ] SVG icons from one family (lucide) and one style per level; no emoji as icons
- [ ] Pressed and hover states don't move the layout
- [ ] Theme tokens only; no hex values in a page's styles
- [ ] Clear pressed feedback on everything tappable; disabled is clear and inert
- [ ] Focus order follows what you see; labels are descriptive
- [ ] Decorative icons next to text are `aria-hidden`; icon buttons have a name and
      announce pressed or expanded state
- [ ] Forms keep their inline errors after a failed save
- [ ] Colour is never the only indicator
