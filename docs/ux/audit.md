# UX audit, 0.6

Every page was measured on a phone (Pixel 7) and a desktop (1440 wide), light and
dark, with `web/scripts/ux-audit.cjs` against the end-to-end box, and three reviewers
went through the screenshots against the UI/UX Pro Max skill's `quick-reference.md`
rules. The skill's full workflow (design system, a guideline search per problem below,
React guidance, Pre-Delivery Checklist) was run after this audit; its results are in
[`design-system/saltbox-ui/`](../../design-system/saltbox-ui/MASTER.md) and
[design-rules.md](design-rules.md), which now cite the skill rule behind each rule.
The box's data is a deliberately busy server, so this also shows how pages cope when
a lot is wrong.

## Measured (phone, dark)

| Page | Screens long | Main buttons | Under 44 px | Text under 12 px |
| --- | --- | --- | --- | --- |
| Home | 5.2 | 6 | 0 | 10 |
| Apps | 2.7 | 5 | 3 | 1 |
| Discover | 2.7 | 8 | 8 | 0 |
| App page, overview | 1.9 | 2 | 0 | 11 |
| App page, logs | 1.6 | 2 | 1 | 2 |
| App page, settings | 5.7 | 3 | 1 | 106 |
| Updates | 1.3 | 3 | 0 | 6 |
| Activity | 1.0 | 1 | 3 | 1 |
| Health | 6.1 | 2 | 0 | 9 |
| Storage, Network, Backups | 1.0 | 0–1 | 0 | 1–3 |
| Library pages | 1.0–1.7 | 0–1 | 0–6 | 0–1 |
| Connect apps | 2.3 | 1 | 0 | 6 |
| Automation | 2.0 | 2 | 21 | 4 |
| Config files | 1.6 | 1 | 0 | 1 |

No console errors and no sideways scrolling anywhere. axe-core: links inside text
told apart by colour only (14, on the app page, Updates and Automation) and a
skipped heading level (Quality profiles).

## Across the app (fix once, everywhere)

- **Too many main buttons.** Home shows 6 at once and gives the least urgent items
  (updates) the filled buttons while "Drive is failing" gets an outline one;
  every Install on Discover and every Update on Apps is filled. (rule 11)
- **Small text.** Section labels, table headers and versions are under 12 px on
  almost every page. (rule: 12 px)
- **Section headings in three styles** on one page (grey sans with an icon, letter-
  spaced mono caps, sentence case). (rule 2)
- **Counts disagree.** Health's menu badge counts down containers and Doctor
  findings, while the page lists Doctor findings, log problems and a failing drive;
  the Updates badge says 6 where Apps says 4; the phone bar shows bare dots. (rule 10)
- **Save buttons look disabled** (dim green) on Automation, Seeding and Config, and
  Automation has two. (rule 16)
- **Small controls:** filter and category chips, checkboxes, the log filter. (rule 18)
- **Same action, several names:** "Update all", "Update apps", "Update all (4)";
  "How to fix it", "See the fix", "What to do", "Review". (rule 12)

## By page, most important first

### Home (#33)
1. The attention list is a feed (12 items, 2.5 screens), and several items carry a
   7-line paragraph. Show the most urgent few, one line each, "Show N more".
2. Updates appear three times (attention items, the Updates card at the bottom, the
   badge). One "N updates ready · Review" row instead.
3. 13 app tiles each saying "Running" hide the stopped and unhealthy ones; tiles open
   either the app or its page with nothing to tell which.
4. The four stat tiles don't line up (values, sub-lines and meters at different
   heights; memory and storage wrap).
5. Empty "Recent activity" card at the end of a 5-screen page.

### Updates and Activity (#35)
1. Three main buttons and three "Check now" buttons on Updates; hashes and commands
   ("5f1f5be → 45def9f", "Run sb update") are the main content.
2. Versions show for Sonarr only; the app names are links that don't look like links.
3. Activity's "Run an sb command" is a disclosure without its arrow, above the list.
4. Activity's empty state doesn't say what will appear; filter chips show with 0.

### Navigation and shell (#32)
1. Phone bar badges are bare dots; More hides Health's problems.
2. On Discover the phone bar highlights More instead of Apps.
3. The top bar shows the host name, not where you are.
4. The update arrow in the sidebar footer is green, the colour for "fine".

### Apps, Discover, app page (#34)
1. App page header: about 630 px on a phone, repeated on every tab; Open and Update
   both filled; Uninstall in the main row.
2. Settings tab: the defaults table is clipped on a phone (columns cut to "tr", "fa"),
   descriptions have words run together ("authenticationbypasses"), the group name
   repeats on every row, defaults show unresolved templates, and overrides need the
   variable name typed by hand.
3. Logs: every entry wraps onto two lines behind a full timestamp; no level filter;
   "Live" is a bare checkbox; the log box is a scroll inside the page's scroll.
4. Apps list: an unlabelled restart icon in every row that looks like refresh;
   problem apps not first; versions shown for one app only.
5. Discover: card categories use different words from the chips; descriptions are
   cut off with no way to read them; alternatives (Plex, Jellyfin, Emby) get no hint.

### Health, Storage, Network, Backups (#36)
1. Health: the failing drive is on screen 4 of 6; resources come first. A "needs you"
   list first, issues collapsed to title and fix.
2. "Dismiss" and "Mark fixed" are used inconsistently and never explained.
3. A restart banner without a restart button; an empty Saltbox services card.
4. Storage's "Disks" lists mount points; free space and the percentage disagree.
5. Network: "Turn on" doesn't say what; no copy button for the SSH command or address.
6. Backups: "Last backup: just now" next to "Last run here: never".

### Library pages and Connect apps (#37)
1. Quality profiles: checkboxes of different sizes, a crowded action row, profile
   names in "In use" that don't match the options, a skipped heading level.
2. Seeding: unclear whether typing a value turns a limit on.
3. Connect apps: an app that isn't there turns into many red "problem" rows;
   "Connect 19" doesn't say what it will do; a step to do yourself has no button.
4. Disc images: its title differs from the overview; the empty state has no time or
   "Check again".

### Automation and Config files (#38)
1. Turning alerts or maintenance off leaves their options active.
2. Two dim Save buttons; native fieldsets and time input; a list of 13 checkboxes.
3. A sentence points to a "System" page that no longer exists.
4. Config files on a phone: the file tabs are cut off and the open file isn't
   visible; errors aren't linked to their file or line.

## Progress

Fixed across the app first, then re-measured on every page (phone, dark):

| Check | Before | After |
| --- | --- | --- |
| Text under 12 px | 165 | 0 |
| Controls under 44 px on a touch screen | 45 | 0 |
| axe-core violations (all pages, phone and desktop, light and dark) | 18 | 0 |
| Main buttons competing on one screen | 41 | 36: Home 6 → 1 (0.5.8); the other pages next |

What it took: monospace text was set at 92 % of its surroundings, so a 12 px label in
mono came out at 11 px; section labels were 11.5 px; the chip style came after the
touch-screen rule and undid it; checkboxes could be squeezed by long labels. Links
inside sentences are now underlined, a disabled main button looks unavailable rather
than dim green, and checkbox rows are 44 px. Also fixed: a setting's description had
its comment lines run together ("authenticationbypasses"); the phone bar lit More on
Discover; Automation pointed to a System page that no longer exists; a stopped app's
Start button was announced as Restart.

Home (#33) in 0.5.8: 5.3 → 2.5 screens on a phone, one main button; details in
[`design-system/saltbox-ui/pages/home.md`](../../design-system/saltbox-ui/pages/home.md).
