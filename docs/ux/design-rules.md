# Design rules

Every page follows these. They come from the 0.6 audit ([audit.md](audit.md)), which
measured every page on a phone and a desktop in light and dark and checked it against
the UI/UX Pro Max guideline set (accessibility, touch, layout, navigation, forms,
feedback). A change to a page is measured before and after with
`web/scripts/ux-audit.cjs`; the numbers below are what it checks.

## Measured on every page

| Rule | Limit |
| --- | --- |
| Main (filled) buttons on one screen | 1 |
| Touch targets on touch screens (buttons, links styled as buttons, chips, inputs, checkbox rows, disclosures) | 44 px tall |
| Text size | 12 px at least; body 14 px |
| Page length on a phone, without in-page navigation | 2 screens |
| Headings | one h1; no level skipped |
| Controls without a name a screen reader can say | 0 |
| axe-core violations | 0 serious or critical |
| Sideways scrolling | none |

## Structure

1. **Page header:** an h1 and one line on what the page is for. Actions for the
   whole page sit in the header, not in a card.
2. **Sections:** an h2 in one style (the same font, size and colour everywhere),
   with an optional icon. A section never repeats the page title.
3. **No cards inside cards on a phone.** A section is a heading and full-width
   items; nested boxes eat the width.
4. **What needs action comes first.** Problems before status, status before
   reference. A failing drive is never below a CPU meter.
5. **Sub-views get their own URL** (a tab, a sub-page), so the back button and
   links work.

## Saying less, better

6. **One line of detail per item.** The explanation sits behind "Details", "How it
   works" or the item's own page.
7. **Plain words first.** Hashes, commands, variable names and paths are secondary
   text or behind "Details"; never the only label.
8. **Status only when it isn't normal.** Thirteen "Running" lines hide the one
   "Stopped".
9. **Empty sections are hidden** or one line. An empty state says what will show
   up there and offers the next step.
10. **Counts agree.** A badge, a heading and a list that count the same things show
    the same number.

## Actions

11. **One main action per screen**, filled. Everything else is outline or text.
    Several items each with an action: outline buttons, the main one at the top.
12. **One name per action everywhere** ("Update all apps", not "Update all",
    "Update apps" and "Update all (4)"), named by outcome ("Turn on web access over
    Tailscale", not "Turn on").
13. **Destructive actions** (uninstall, delete, remove) are never in the main row:
    a menu or a danger section, with a confirmation that says what goes.
14. **Icon-only buttons** have a label (`aria-label`) and a tooltip, and never look
    like a different action (restart is not a refresh arrow).

## Forms

15. **A master switch disables what depends on it**, visibly.
16. **One save model:** each setting saves as it changes with a "Saved" note, or one
    "Save changes" that appears only when something changed. A disabled button looks
    disabled and says why.
17. **Every field has a visible label**; a placeholder is an example, never the label.
18. **Checkboxes and switches** are full-width rows at least 44 px tall, the box
    centred on its label.

## Look

19. **Colour has one meaning each:** red broken, amber needs a look, blue an update or
    information, green fine. Never the only signal: a word or an icon goes with it.
20. **Links inside text are underlined.**
21. **Mono only for addresses, versions, paths and code.**
22. **Long values** (URLs, paths, keys) wrap at separators or scroll in their box;
    they never break mid-word across a table cell.
