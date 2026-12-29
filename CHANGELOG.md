# Changelog

Notable changes to Saltbox UI. Versions match the GitHub releases; dates are UTC.
This file is kept by hand so the history reads the way the work actually went.

## [1.3.0] — 2026-12-29

### Added

- **Replace a drive** (Storage). Copies an old or failing drive to a new one while your apps
  run, then changes them over in one step: the apps that use your files stop, what changed
  since is copied, the two drives are compared, and everything starts again. The old drive is
  never erased. The copy carries on after a restart, and a change-over that fails or is cut
  off is put right by itself. With alerts on, you are told when it needs you. (#18)

### Fixed

- `sbx web disable --purge` refuses while a drive being replaced is mounted in its folder,
  instead of deleting what was copied to it.

## [1.2.0] — 2026-12-29

### Added

- **Add a drive** (Storage). Choose an unused drive and it is formatted, mounted by label and
  added to the mergerfs pool, with your apps running throughout. Drives in use can't be
  chosen, and one with anything on it is erased only after you type the end of its serial
  number. (#16)
- **Fast drives** (Storage). An SSD can stay out of the pool and take Plex's transcodes and
  SABnzbd's unfinished downloads, each with one button.

### Fixed

- "Run again" on a finished Recyclarr sync or Saltbox UI update started an `sb install`
  instead. It is now offered only for `sb` jobs.

## [1.1.0] — 2026-12-29

### Added

- **An anime library** (Library, Anime). One button sets up a second Sonarr for anime
  series, with its own folder and Plex library. It connects itself once it runs, and gets
  the TRaSH Guides anime profile if you use Quality profiles here. (#26, #27, #28)
- **Move the anime you already have** out of TV Shows, one show or all at once, with
  progress and the time left. The first Sonarr keeps a show until Sonarr Anime has every
  episode of it, and no file is deleted. (#29)
- **Move new anime by itself**, off until you turn it on: Seerr can only send requests to
  your first Sonarr, so anime among them is moved once its downloads are in. Connect apps
  also checks that Seerr looks in the Anime library. (#30)

### Fixed

- Quality profiles no longer says a profile is missing from an app that was never meant to
  have it (the 1080p one from Radarr 4K, for example).

## [1.0.0] — 2026-12-29

A check of the whole app for security and speed, with what it found fixed, and updates
that undo themselves. It is 1.0 because it is finished for what it set out to do, not
because many servers have run it: see Status in the README.

### Security

- **A container could tie up the daemon.** A hostile Cleanuparr database could keep it
  busy without end, and a hostile Bazarr or Autoscan config took 17.8 seconds and 681 MB
  to read. Both are now refused straight away.
- What Docker, git, systemctl and an app's log print is read up to a limit, and a command
  that hangs is given up on instead of waited for.
- Container labels are no longer in the API's answers.
- The packages the web app is built with are updated (`npm audit` listed 6; none of them
  is part of the app itself).

### Fixed

- **"Loading your server…" that never ends.** A drive that stops answering (a pulled USB
  disk, a network share that is gone) hung every page. Each drive is now asked on its own
  with a time limit; the pages load, and Home, Storage and one alert say which drive it is.
- Loading says when it takes longer than usual, and is given up after 90 seconds.
- A refresh that fails keeps the page on the screen instead of replacing it with an error.
- The Health count in the menu is what Health lists; apps that are down count on Apps.
- Storage's percentage now agrees with the free space beside it.
- With large text, Search is no longer cut off and Home's tiles no longer overflow.
- Each page has one filled button, so it is clear which one matters most.

### Changed

- **An update that doesn't start is undone.** The new version has to show that it loads
  and serves before the daemon restarts on it; if it can't, the version before is put
  back. This works for updates made from 1.0.0 onwards.
- The page is compressed (526 KB of code is sent as 162 KB) and kept by the browser.
- Several browsers asking at once share one answer instead of each starting the work.
- CI installs the last release, updates it to the new version, checks that settings
  survive, and checks that a broken update is undone.

## [0.5.12] — 2026-12-24

### Added

- **Cleanuparr, in Connect apps.** When it is installed, Connect apps creates its login
  (your Saltbox account), connects every Sonarr, Radarr and Lidarr (the 4K ones too),
  qBittorrent and SABnzbd, and has it deal with stuck torrents: one from a public
  tracker that makes no progress for 2 hours is removed, blocked, and searched for
  again. Private trackers are left alone, nothing counts as stuck while the internet
  is down, and anything already set in Cleanuparr is kept. Its other cleaners
  (failed imports, seeding, malware) stay off.

## [0.5.11] — 2026-12-24

### Fixed

- **"This directory does not appear to exist inside the container" stayed up after the
  folder was created**, because Sonarr, Radarr and Lidarr look again only every six
  hours or when they restart. Connect apps now has them look again at once, and clears
  a message left over from before. An app that still can't see the folder is named,
  with what to do.

## [0.5.10] — 2026-12-24

### Added

- **Prefer Usenet, in Connect apps.** With both SABnzbd and qBittorrent set up, each
  Sonarr and Radarr (the 4K ones too) now holds a new torrent back for 60 minutes, so
  the NZB gets there first. Quality and custom format score still come first, as those
  apps always rank them, and searches you start yourself don't wait. A choice already
  made in an app (torrents first, only one of the two, another delay) is left alone.

## [0.5.9] — 2026-12-24

### Fixed

- **Discover left out apps whose Saltbox docs page isn't finished**, Cleanuparr among
  them. Any app with a web page of its own is now listed: nine more on today's Saltbox
  and Sandbox (Booklore, Cleanuparr, Homarr Legacy, Kapowarr, Koito, slskd, Sure,
  Suwayomi and Traccar).
- **"This directory does not appear to exist inside the container" in Sonarr and
  Radarr after setting up SABnzbd.** SABnzbd makes a category's folder only when its
  first download finishes. Connect apps now creates the folders, and offers to on a
  server where only the categories were set up.

## [0.5.8] — 2026-12-01

Home, reworked (#33): the first page of the 0.6 revamp. On a phone it is 2.5 screens
long instead of 5.3, with one main button instead of six. Measurements and the
reasons for each change are in
[design-system/saltbox-ui/pages/home.md](design-system/saltbox-ui/pages/home.md).

### Changed

- **The heading says how many problems need you** ("9 problems need you", or
  "Everything is running") and when Home last heard from the server. If it stops
  hearing, it says so instead of showing old numbers as current.
- **The three most severe problems, then "Show N more".** Only the worst one's fix is
  a filled button. Long details stop at two lines when the button opens the page
  with the full text.
- **Updates are one row**: "6 updates available: 4 apps, Saltbox, Saltbox UI", with
  "Review updates". They are no longer mixed into the problems, and the count only
  appears once it is complete.
- **The four tiles line up**: label, value, meter, one line under it.
- **Your apps shows only apps with a web page**; each tile opens the app. A status
  shows only when an app isn't running fine, and long names wrap instead of being
  cut off.
- **Media cards say when they stopped refreshing.**
- "Recent activity" is hidden when there is none.
- Every problem's link reads "How to fix".

## [0.5.7] — 2026-11-30

The first part of the 0.6 revamp: every page was measured on a phone and a
desktop, light and dark ([docs/ux/audit.md](docs/ux/audit.md)), and the rules the
pages follow from now on are in [docs/ux/design-rules.md](docs/ux/design-rules.md).
These are the fixes that apply everywhere.

### Changed

- **No text under 12 px** (there were 165 pieces on the phone pages): monospace was
  drawn at 92 % of its surroundings, and section labels were 11.5 px.
- **Every control at least 44 px tall on a touch screen**, filter and category chips
  and checkbox rows included (45 were smaller); checkboxes no longer shrink next to
  a long label.
- **Links inside sentences are underlined**, so colour isn't the only sign; the
  accessibility checker's 18 findings are down to none.
- **A main button that can't be used looks unavailable** instead of a dimmer green.

### Fixed

- A setting's description on an app's Settings tab ran its lines together
  ("authenticationbypasses").
- On a phone, Discover lit up More in the bottom bar instead of Apps.
- Automation pointed to a System page that no longer exists.
- A stopped app's Start button on Apps was announced as "Restart".
- Quality profiles skipped a heading level.

## [0.5.6] — 2026-11-30

### Added

- **Progress for moving 4K films.** Radarr moves one film at a time (it runs a
  single disk-heavy command at once), and a film moved to a folder on another
  drive of the pool is copied, not renamed, so a run of 20 can take hours. The
  4K page now shows how many are done of how many, the film moving now and for
  how long, how many wait, and the time left at the speed the finished moves
  went (taken from Radarr's own start and end times). Moves started by an
  earlier version get their sizes from Radarr, so the estimate covers them too.

## [0.5.5] — 2026-11-30

### Fixed

- **4K films already in Movies were still missed.** On one server Radarr had
  measured 18 of 68 files, and labelled known 4K films 720p from their names,
  so 0.5.4 still found 2 of 23. Plex measures every file it adds, so its sizes
  now come first, matched to Radarr's films by file path; Radarr's own
  measurement and then its label are used only where Plex has nothing.
- **Moving every film onto a 1080p profile could cost 4K files.** Radarr takes a
  4K file it labels 720p for a lesser one, and on a 1080p profile would replace
  it with a 1080p download. "Move all onto" on Quality profiles now leaves
  films with a 4K file (as Plex or Radarr measured it) on their profile when
  the new one takes no 4K, and says how many it kept back.

## [0.5.4] — 2026-11-30

### Fixed

- **4K films already in Movies were missed.** They were found by Radarr's quality
  label, which comes mostly from the file's name at import, so a 4K file named
  without "2160p" was taken for 1080p: on one server, 2 of 23. They are now found
  by the picture size Radarr measured (3,200 pixels wide or more, so a wide
  3840x1600 film counts), and by the label only for a file Radarr hasn't
  measured; the card says how many those are and how to have Radarr measure
  them.
- **A mislabelled 4K file moved to Radarr 4K kept its 1080p label**, so Radarr 4K
  could take it for a lesser copy and replace it. The import now gives it the
  matching 2160p quality (Bluray-1080p becomes Bluray-2160p, a remux stays a
  remux).

### Changed

- **Library is an overview with a page per job.** It was four long cards on one
  page (four screens on a phone). It now lists 4K copies, Quality profiles,
  Seeding and Disc images, each with a line on how it stands, and each opens
  its own page (`/library/4k`, `/library/profiles`, `/library/seeding`,
  `/library/disc-images`) with a way back.
- **4K copies shows its setup as steps** ("Step 2 of 3", with what's done), one
  main button at a time, and links to Quality profiles rather than pointing
  "above". The longer explanation is under "How it works".
- **Bigger touch targets.** On touch screens every button, small ones included,
  and every expandable heading is at least 44 px tall; Health's sort headers
  were 17 px.

## [0.5.3] — 2026-11-30

### Changed

- **4K films on a profile that accepts 4K can be moved too.** They used to wait
  until you had put them on a 1080p profile yourself, which left your Radarr
  holding a 4K file on a 1080p profile in between. Now the move puts the film
  on a 1080p profile (HD Bluray + WEB when there is one) at the safe moment:
  after its 4K file has gone and before the 1080p search. A film waits only
  when your Radarr has no 1080p profile at all.

## [0.5.2] — 2026-11-30

### Added

- **Move the 4K films you already have into the 4K library.** The 4K copies
  card lists films in your Radarr whose file is 2160p. For the ones you pick,
  Radarr 4K takes the film over and imports its file by moving it into
  `Movies-4K` (Radarr does the move; nothing is deleted), so in Plex it moves to
  Movies 4K. Once Radarr 4K has the file, your Radarr looks again and searches
  for a 1080p copy. A film whose 1080p profile would accept 4K (such as Any)
  waits until it is on a 1080p profile, so Radarr can't fetch 4K again. Moves
  are carried on in the background, a step a minute, and a failed import is
  reported with nothing moved.

### Not yet checked

- The move uses Radarr's own Manual Import, checked against Radarr's source, and
  is tested against a simulated Radarr; it has not yet moved a real film.

## [0.5.1] — 2026-11-30

### Fixed

- **A Radarr added after the quality profiles were saved got none.** Recyclarr's
  config lists the instances there were when it was saved, and Save stayed off
  until a tick changed, so Radarr 4K was never given its 4K profile. The
  Quality profiles card now names an instance the saved config leaves out and
  offers Save. Its per-instance line says "When saved", since that is what it
  shows.
- The 4K copies card says when new copies would get Radarr 4K's own profile, and
  to save and sync Quality profiles for the TRaSH Guides 4K one.

## [0.5.0] — 2026-11-30

4K copies: every film in 1080p, which plays everywhere without converting, and a
4K copy only of the films you ask for.

### Added

- **A 4K Radarr, from the Library page.** The 4K copies card adds `radarr4k` to
  Saltbox's `radarr_instances`, runs `sb install radarr` as a job, then connects
  the new instance on its own: its `Movies-4K` folder, download clients,
  Prowlarr, Autoscan and settings.
- **4K copies on request.** Mark a film from the card (it searches your
  library) or tag it `4k` in Radarr; it gets a copy in Radarr 4K, which
  searches for it. Unmarking deletes the 4K copy and its files, after asking,
  and never the 1080p film. Only copies this added are ever removed; nothing is
  removed if the `4k` tag disappears from Radarr; and a scheduled sync holds
  back more than three removals at once until you confirm.
- **Quality profiles per instance.** With a 4K instance, Recyclarr gives it the
  chosen 2160p profiles and the first instance the rest (and a 4K instance
  with none chosen gets the TRaSH Guides' 4K default).
- **A Movies 4K library in Plex**, and a step saying to share it only with
  people who watch on a 4K screen with a fast connection, so everyone else
  plays the 1080p library without converting.
- **Seerr 4K requests**: a check that Seerr has a 4K server pointing at
  Radarr 4K, with the exact steps until it does.

### Fixed

- **Autoscan and instances added later.** Saltbox writes Autoscan's config only
  when Autoscan is first installed, so an instance added afterwards had no
  trigger, and its new files reached Plex only on Plex's own scans. Connect
  apps now adds the missing trigger and restarts Autoscan.

### Not yet checked

- None of this has run against a real Radarr 4K yet; it is tested against
  recorded API behaviour. Sharing in Plex and the 4K server in Seerr are steps
  you do in those apps (checked from Seerr's settings).

## [0.4.0] — 2026-11-30

The Doctor: checks for the problems that broke a real Saltbox server, each found
by hand only after something had already gone wrong.

### Added

- **The Doctor**, at the top of Health. Its checks run every 15 minutes and when
  you ask. Each finding says what is wrong in plain words, shows what was found,
  and, where it is safe, offers a fix that says exactly what it will change
  before it runs. Findings go to Home's attention list (most urgent first) and
  the Health count; with alerts on, each new one goes to your phone once.
  Findings can be dismissed, and come back if what was found changes.
- **Plex advertising an address that isn't the server's**, so devices at home
  connect through the internet and are treated as remote. The fix sets
  `plex_role_lan_ip` and `plex_role_open_main_ports` and reruns the Plex role.
- **Plex converting on the CPU while the server has a GPU**, saying whether
  Plex's container lacks the GPU or Plex's settings don't use it.
- **Plex behind Cloudflare's proxy**, read the way Saltbox decides it. The fix
  turns only Plex's record to DNS only.
- **Plex's transcode folder on a USB, SMR or spinning drive**, from the folder
  Plex actually uses; a mergerfs pool is checked drive by drive. When the system
  SSD has room, the fix moves transcodes to `/opt/transcodes/plex`.
- **Disks that can stop the server starting:** a data drive without `nofail`
  (urgent when it is missing now; the fix keeps a copy of `/etc/fstab` and
  refuses a result `findmnt --verify` likes less), empty mount folders that
  downloads could fill (the fix locks them with `chattr +i`, underneath the
  mounted drives), and a second disk that can boot another system.
- **A network port linked slower than both ends support**, usually the cable.
- **Now Playing says how and why a stream is converted:** on the GPU or the
  CPU, and the reason from Plex's own decisions (burned-in subtitles, a codec
  the device can't play, a lower quality, or only the sound), with what to try.

### Changed

- **Jobs wait for another package installation** (often Ubuntu's own updates
  right after a boot) instead of failing part way, for up to 15 minutes, saying
  so in the job's log. dpkg's lock is only asked about, never taken.
- **The Saltbox version card** names each checkout ("Saltbox", "Sandbox
  (community apps)") and shows the branch only when it isn't the default.

### Not yet checked

- The Doctor's checks are tested against recorded command output, and the two
  file fixes against real `findmnt`, `lsattr` and `chattr` on a test machine.
  They have not yet run on a real Saltbox server.

## [0.3.1] — 2026-11-17

### Fixed

- **CPU shows how busy the CPUs are.** Home and Health showed the load average
  per core as "CPU", which read 100% on a server that was mostly idle. The load
  average also counts processes waiting on disks and network mounts (rclone,
  mergerfs, a slow or failing drive), so it can sit far above the core count
  while the CPUs do little. CPU is now measured from `/proc/stat` between two
  readings; the time spent waiting on disks is shown beside it (on Home when it
  passes 10%), and the load average stays on Health for reference.

## [0.3.0] — 2026-11-17

A redesign: a new look, and a menu built around where people look for things.

### Changed

- **A grouped menu.** Home, Updates and Activity; Apps (Installed, Discover);
  Media (Library, Connect apps); Server (Health, Storage, Network & access,
  Backups, Automation); Settings (Config files). Updates and Health carry a
  count when something is waiting.
- **System is split up.** It held a dozen unrelated things. Load, log problems,
  drive health and Saltbox's services are now on **Health**; disks and mounts
  on **Storage**; Tailscale on **Network & access**; backups on **Backups**.
  Old links to `/system` land on the right page.
- **One Updates page** for everything that can be updated: apps with a newer
  image (each with its version change and its own Update button), Saltbox's
  `sb update`, and Saltbox UI. They used to be on two different pages.
- **Phones get every page.** The bottom bar is Home, Apps, Updates, Activity
  and More; More opens the whole menu. Library, Connect apps and Automation
  used to be reachable only through links on other pages.
- **Home starts with the server at a glance:** uptime, CPU, memory and storage,
  each leading to the page with the detail.
- **A new look ("ops terminal"):** near-black or paper-white surfaces, hairline
  borders, a green accent, page titles and labels in JetBrains Mono and text in
  Inter. It follows the device's light or dark setting. Both fonts are bundled
  (SIL Open Font License), so the page still loads nothing from elsewhere.

### Accessibility

- The theme's text colours meet 4.5:1 contrast against the surfaces they are
  used on, in both themes, and form fields have a 3:1 edge.
- A "Skip to content" link, and after each page change the reading position
  moves to the page's content rather than staying in the menu.
- Buttons and fields grow to 44 px on touch screens.
- The menu says which page is current to screen readers, and the counts are
  read out in words ("6 updates available").
- Reduced motion turns off the remaining animations.

## [0.2.8] — 2026-11-17

### Added

- **Release notes for app updates.** An app with an update waiting has a
  "What's new" card on its page, with the app's own release notes from GitHub
  for every release between the version it runs and the one it would update to
  (betas only when the update is to one). The newest is open; the others fold
  away. It covers Sonarr, Radarr, Prowlarr, Lidarr, Bazarr, Overseerr,
  Tautulli, SABnzbd, NZBGet, Jellyfin, Traefik, Authelia, Gluetun, Unpackerr
  and Scrutiny. Other apps keep the version change and the releases link.
- GitHub is asked only when someone opens an app that has an update, at most
  once every six hours per app (15 minutes after a failure), without signing
  in. The notes are shown as plain text, and only links to the app's own
  GitHub release pages are kept.

## [0.2.7] — 2026-11-17

### Added

- **A newer Saltbox UI shows in the sidebar.** When an update is available, a
  small arrow appears beside the version in the bottom left on every page.
  Hovering says what is available; clicking it opens the update on the System
  page.

## [0.2.6] — 2026-11-17

### Changed

- **A new Library page** holds quality profiles (Recyclarr), disc images and
  seeding limits, which used to sit at the top of Connect apps. They are about
  how your shows and films are handled, not about connecting apps, so they were
  hard to find there. Connect apps now holds only the connections. On a phone,
  the Apps page links to both. Search finds the page under "quality profiles",
  "disc images" and "seeding", and the seeding line on Home opens it. The
  advice shown for disc-image errors in app logs points there too.

## [0.2.5] — 2026-11-17

A bug hunt: eight things noticed in daily use, seven fixed here.

### Fixed

- **Connections no longer list problems for Sonarr, Radarr and Prowlarr that
  are not there.** Saltbox limits the hostnames the *arr apps answer to
  (`AllowedHosts`), and the daemon talked to them by container IP, so each
  request got "400 Bad Request – Invalid Hostname". Requests still go to the
  container's IP but now name the app as Saltbox's own containers do
  (`Host: sonarr:8989`). Errors from an app are shown as plain text rather than
  its HTML error page.
- **Coming up shows what is on its way.** It read the same calendars, so it was
  empty for the same reason. Films are now listed by their next release after
  today (in cinemas, digital or physical, whichever is first) and say which.
  When a calendar cannot be read, the card says which one rather than
  "Nothing monitored".
- **Home and the Apps page load faster.** One request read and parsed the
  Saltbox inventory about two hundred times; it is now parsed once per change
  to the file. The container list comes from two `docker` commands instead of
  one Docker API call per container (about 1.5 s for 22 containers on the test
  box) and is reused for three seconds, cleared whenever a container is
  started, stopped, restarted, removed or installed.
- **A finished update goes away at once.** When an install or update job ends,
  the images it pulled are marked current straight away and every page
  showing apps and updates refreshes. Update buttons are disabled while a job
  runs, so the same update can no longer be started twice.
- The sidebar is a named landmark ("Sidebar"), so screen readers can tell it
  from Home's side rail, and the end-to-end test that reads it no longer
  matches both.

### Added

- **What an update brings:** the app page, the Apps list and the updates card on
  Home show the version an app is on and the one it would move to (for example
  `4.0.10 → 4.0.11`), read from the published image's labels, with a link to
  the app's releases where it has one.

### Changed

- **Discover hides installed apps** by default; untick "Hide installed" to see
  them. Searching still finds everything.
- **Tailscale:** the "Web app over Tailscale" card now gives the address to
  open in a browser. The `ssh` command it used to show moved to its own section,
  "Server terminal over Tailscale".

## [0.2.4] — 2026-11-17

### Security

- **App icons are bundled with the web app** instead of being fetched from each
  app. Loading `https://<app>.<domain>/favicon.ico` made the browser send the
  domain-wide sign-on cookie to every app whenever Home was opened, so a
  compromised app image could have read the admin's session. 191 of the 234
  catalog apps have an icon, taken from
  [dashboard-icons](https://github.com/homarr-labs/dashboard-icons) at a pinned
  commit and re-encoded as small WebP images (never SVG); the rest keep their
  monogram. This closes the known limitation listed under 0.2.3.
- **The page now loads images only from its own origin** (`img-src 'self'
  data:`), which also removes a ready channel for sending data out.

### Changed

- Icons now also show for apps that are not installed yet (the catalog, and the
  Manage and Install entries in search), where there was only a monogram before.

## [0.2.3] — 2026-11-17

A security and robustness pass. An independent, whole-codebase review drove the
changes; each finding was reproduced before it was fixed, and each fix ships with
a test.

### Security

- **The daemon confirms the sign-on session itself on proxied requests**, rather
  than trusting the `Remote-User` / `Remote-Groups` headers. A Traefik router an
  app defines in its own container labels could otherwise reach the daemon's
  service, add the proxy token (which Traefik shows to every container) and set
  those headers, reaching the root API as an admin without ever signing in. The
  daemon now hands the request's own session cookie to the sign-on's verify
  endpoint and admits only the user it answers with; a label router cannot
  produce the admin's cookie. `SALTBOX_UI_VERIFY_SESSION=off` restores the old
  header-trust behaviour (only if the daemon cannot reach the sign-on) and
  `SALTBOX_UI_SSO_CONTAINER` names the provider's container when it is not the
  default.
- **The terminal installer re-execs through sudo with an isolated interpreter
  (`-I`)**, so root no longer imports a module an app container could plant in
  the current folder.
- **The installer's text widgets strip terminal escape sequences** from app
  output and cloud folder names, so a container cannot repaint root's terminal,
  set its window title or write its clipboard.
- **A recurring error's latest line is masked before it is cut**, so a secret
  that straddles the cut no longer shows its leading characters in the web app or
  in a prompt sent to Claude.
- **rclone's timeout message no longer includes the command**, which can carry a
  typed answer such as a storage password.

### Reliability

- **A container can no longer freeze or exhaust the root daemon with oversized
  input.** The log scanner, the SABnzbd and Bazarr config readers, the container
  registry's challenge parser, the VPN-port reader and piped job output all now
  cap or bound the work they do on data a container controls.
- **A source-checkout update that fails after pulling is finished by the next
  run**, instead of being reported as "already up to date" and leaving the daemon
  to restart without its new dependencies.
- **Smaller fixes:** a non-finite number in an app's answer no longer makes a
  whole page fail; a registry's malformed token answer no longer stops the update
  check for every image; a structured config or inventory save onto a file that
  already has a duplicate key is refused instead of silently dropping the value
  Ansible honours; and a status poll can no longer make a job start fail by
  racing it for the job lock.

### Known limitation (fixed in 0.2.4)

- App icons were still loaded from each app's own address, which sends the
  browser's domain-wide sign-on cookie to that app; a compromised app image could
  read it.

## [0.2.2] — 2026-11-16

- Uninstalling an app also removes it from other apps' settings (its Unpackerr
  section, its Prowlarr application).
- The log-problem explainer is given the Saltbox documentation for the app it is
  explaining.
- Find films that Radarr or Sonarr hold as disc images (`.iso`, `.img`) and
  replace them with proper releases.
- First public release; the earlier history was squashed.

Earlier releases (0.2.1 and 0.2.0) are on the
[releases page](https://github.com/syms-dev/saltbox-ui/releases).
