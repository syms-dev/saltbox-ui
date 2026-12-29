// Measures every page on a phone and a desktop, light and dark, against docs/ux/design-rules.md.
// Usage (from web/, with the e2e box running: ../.venv/bin/python -m tests.e2e_box --port 8799 --token audit):
//   node scripts/ux-audit.cjs <output folder> http://127.0.0.1:8799
// VIEW=phone (or small-phone, phone-landscape, desktop) measures one view: run the four at once.
// Writes audit.json (per page: screens long, main buttons, small targets, tiny text, headings,
// unnamed controls, words, axe-core violations, console errors) and full-page screenshots.
const { chromium, devices } = require('playwright');
const fs = require('fs');
const OUT = process.argv[2],
  BASE = process.argv[3];
const AXE = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');
const PAGES = [
  '/',
  '/apps',
  '/apps/discover',
  '/apps/saltbox/sonarr',
  '/apps/saltbox/sonarr?tab=logs',
  '/apps/saltbox/sonarr?tab=settings',
  '/updates',
  '/activity',
  '/health',
  '/storage',
  '/storage/add',
  '/storage/replace',
  '/network',
  '/backups',
  '/library',
  '/library/4k',
  '/library/anime',
  '/library/profiles',
  '/library/seeding',
  '/library/disc-images',
  '/connect',
  '/automation',
  '/config/accounts',
  '/config/inventory',
];
// The skill's pre-delivery checklist asks for a small phone (375 px) and landscape too.
const VIEWS = [
  ['phone', devices['Pixel 7']],
  ['small-phone', { viewport: { width: 375, height: 667 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true }],
  ['phone-landscape', devices['Pixel 7 landscape']],
  ['desktop', { viewport: { width: 1440, height: 900 } }],
];
(async () => {
  const b = await chromium.launch();
  const results = [];
  for (const [view, dev] of VIEWS.filter(([name]) => !process.env.VIEW || process.env.VIEW === name))
    for (const scheme of ['dark', 'light']) {
      const ctx = await b.newContext({
        ...dev,
        bypassCSP: true,
        colorScheme: scheme,
        extraHTTPHeaders: { Authorization: `Bearer ${process.env.TOKEN ?? 'audit'}` },
      });
      const p = await ctx.newPage();
      const errors = [];
      p.on('console', (m) => {
        if (m.type() === 'error') errors.push(m.text().slice(0, 160));
      });
      for (const path of PAGES) {
        errors.length = 0;
        await p.goto(BASE + path);
        await p.waitForTimeout(2200);
        const m = await p.evaluate((touch) => {
          const main = document.querySelector('main') || document.body;
          const vis = (e) => {
            const r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
          };
          const controls = [
            ...main.querySelectorAll('button, a.button, summary, select, input:not([type=hidden])'),
          ].filter(vis);
          const target = (e) => (e.matches('input[type=checkbox], input[type=radio]') && e.closest('label')) || e; // a box inside a label is tapped by its row
          const small = touch
            ? controls
                .filter((e) => target(e).getBoundingClientRect().height < 43.5)
                .map((e) => (e.textContent || e.getAttribute('aria-label') || e.tagName).trim().slice(0, 30))
            : [];
          const primaries = [...main.querySelectorAll('button.primary, a.button.primary')]
            .filter(vis)
            .map((e) => e.textContent.trim().slice(0, 30));
          const tiny = [...main.querySelectorAll('*')]
            .filter(
              (e) =>
                vis(e) &&
                [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()) &&
                parseFloat(getComputedStyle(e).fontSize) < 12,
            )
            .map((e) => e.textContent.trim().slice(0, 30));
          const heads = [...main.querySelectorAll('h1,h2,h3,h4')].filter(vis).map((h) => Number(h.tagName[1]));
          const skips = heads.filter((l, i) => i > 0 && l > heads[i - 1] + 1).length;
          const unnamed = [...main.querySelectorAll('button, a, input, select, textarea')].filter(
            (e) =>
              vis(e) &&
              !e.closest('[aria-hidden="true"]') &&
              !(
                e.getAttribute('aria-label') ||
                e.getAttribute('title') ||
                e.textContent.trim() ||
                (e.id && document.querySelector(`label[for="${e.id}"]`)) ||
                e.closest('label') ||
                e.getAttribute('placeholder')
              ),
          ).length;
          // Form fields under 16 px make iPhones zoom in (QR readable-font-size).
          const smallFields = touch
            ? [...main.querySelectorAll('input:not([type=checkbox]):not([type=radio]), select, textarea')].filter(
                (e) => vis(e) && parseFloat(getComputedStyle(e).fontSize) < 16,
              ).length
            : 0;
          const words = main.innerText.split(/\s+/).filter(Boolean).length;
          const cards = main.querySelectorAll('section.card, .card').length;
          return {
            screens: +(document.documentElement.scrollHeight / innerHeight).toFixed(1),
            sideways: document.documentElement.scrollWidth > innerWidth + 1,
            controls: controls.length,
            small,
            primaries,
            tiny: [...new Set(tiny)].slice(0, 12),
            tinyCount: tiny.length,
            h1: heads.filter((l) => l === 1).length,
            skips,
            unnamed,
            smallFields,
            words,
            cards,
          };
        }, view !== 'desktop');
        await p.addScriptTag({ content: AXE });
        const axe = await p.evaluate(async () => {
          const r = await window.axe.run(document, { resultTypes: ['violations'] });
          return r.violations.map((v) => ({
            id: v.id,
            impact: v.impact,
            n: v.nodes.length,
            sample: v.nodes.slice(0, 3).map((n) => n.target.join(' ').slice(0, 80)),
          }));
        });
        const name = `${view}-${scheme}${path.replace(/[/?=]/g, '_')}`;
        if (scheme === 'dark' || view === 'phone') await p.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
        results.push({ view, scheme, path, ...m, axe, consoleErrors: [...errors] });
        process.stdout.write('.');
      }
      await ctx.close();
    }
  fs.writeFileSync(`${OUT}/audit.json`, JSON.stringify(results, null, 1));
  await b.close();
  console.log(' done', results.length);
})();
