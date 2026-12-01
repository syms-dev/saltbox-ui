# App page (overview, logs, settings)

> Overrides and adds to [`MASTER.md`](../MASTER.md) for this page. Rules are numbered as in
> [`docs/ux/design-rules.md`](../../../docs/ux/design-rules.md) (each cites its skill source);
> findings are from [`docs/ux/audit.md`](../../../docs/ux/audit.md). Issue #34.

**Job:** look after one app: open it, update it, read its log, change its settings.

**First on screen:** the app's name, status and its one main action (Open), compact on a phone (rule 1, QR `content-priority`).

## Do
- Header on a phone: name, status, Open, and a "⋯" menu for Restart, Reinstall; the update as a banner (rules 13, 15).
- Uninstall in a separate danger section with a confirmation that says what goes (rule 14).
- Settings: groups as collapsible sections, each setting a card on a phone with a readable name, the variable name as secondary text, the resolved default, and an Override button with an input that fits the type (rules 2, 19, 26).
- Pending overrides show a banner: "applies on reinstall · Reinstall now" (rule 16).
- Logs: short time, level as a word, message with a hanging indent; level filter; Live shows streaming or paused with "jump to latest"; one scroll, not a box inside the page (rules 7, 8, 24).
- Links inside text underlined; one link to each place (rules 28, 18).
