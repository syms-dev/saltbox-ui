import type { Page } from '@playwright/test';

import { E2E_TOKEN } from '../playwright.config';
import { confirm, dialog, expect, jobOutcome, test } from './fixtures';

/**
 * Home shows the three most severe problems; this opens the rest ("Show N more"). Problems
 * arrive from several requests, so the button can move as it is clicked: retry until open.
 */
async function showAllProblems(page: Page): Promise<void> {
  const toggle = page
    .getByRole('region', { name: 'Needs attention' })
    .getByRole('button', { name: /^Show (\d+ more|fewer)$/ });
  await expect(async () => {
    if ((await toggle.getAttribute('aria-expanded', { timeout: 2_000 })) !== 'true') await toggle.click();
    await expect(toggle).toHaveAttribute('aria-expanded', 'true', { timeout: 1_000 });
  }).toPass({ timeout: 20_000 });
}

test.describe('daemon access', () => {
  // Node's fetch, not Playwright's request context, which carries the configured token.
  test('refuses API calls and job starts without the right token', async ({ baseURL }) => {
    const call = async (path: string, init: RequestInit = {}): Promise<number> =>
      (await fetch(`${baseURL ?? ''}${path}`, init)).status;
    expect(await call('/api/meta')).toBe(401);
    expect(await call('/api/openapi.json')).toBe(401);
    expect(await call('/api/state/facts?secrets=true')).toBe(401);
    expect(await call('/api/containers/sonarr/logs')).toBe(401);
    const start = { body: JSON.stringify({ kind: 'install', tags: ['sonarr'] }), method: 'POST' };
    expect(await call('/api/jobs', start)).toBe(401);
    expect(await call('/api/containers/sonarr/stop', { method: 'POST' })).toBe(401);
    expect(await call('/api/meta', { headers: { Authorization: `Bearer ${E2E_TOKEN}x` } })).toBe(401);
    expect(await call('/api/meta', { headers: { Authorization: `Bearer ${E2E_TOKEN}` } })).toBe(200);
  });

  test('refuses actions from a sibling site even with the token', async ({ baseURL }) => {
    const headers = { Authorization: `Bearer ${E2E_TOKEN}`, 'Sec-Fetch-Site': 'same-site' };
    for (const path of ['/api/saltbox/update', '/api/containers/sonarr/restart']) {
      expect((await fetch(`${baseURL ?? ''}${path}`, { headers, method: 'POST' })).status).toBe(403);
    }
  });
});

test.describe('home', () => {
  test('says what needs attention and launches apps', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('heading', { level: 1 })).toContainText(/problems? needs? you/);
    await expect(page.getByText(/^Updated /)).toBeVisible(); // when Home last heard from the server
    const attention = page.getByRole('region', { name: 'Needs attention' });
    // The most severe first, three of them, and only the first fix is a filled button.
    await expect(attention.getByRole('listitem')).toHaveCount(3);
    await expect(attention.locator('.primary')).toHaveCount(1);
    await showAllProblems(page);
    await expect(attention).toContainText('Prowlarr is unhealthy');
    await expect(attention).toContainText('Dozzle is not running');
    // Updates are one row, not items in the list. The first visit starts the update check.
    await expect(attention).not.toContainText('update available');
    await expect(page.getByRole('region', { name: 'Updates' })).toContainText(
      '6 updates available: 4 apps, Saltbox, Saltbox UI',
      { timeout: 20_000 },
    );
    const sonarr = page.getByRole('link', { name: 'Open Sonarr (sonarr.e2e.example)' });
    await expect(sonarr).toHaveAttribute('href', 'https://sonarr.e2e.example');
    await expect(sonarr).toHaveAttribute('target', '_blank');
    // Apps without a web page are on Apps, not in the launcher.
    await expect(page.getByRole('link', { name: /^Open Gluetun/ })).toHaveCount(0);
  });

  test('says which updates want a reboot and restarts the server on request', async ({ page }) => {
    await page.goto('/');
    // The foot of the sidebar names this app and its version, and nothing else.
    // Home has a second aside (its side rail), so the sidebar is found by its name.
    const sidebar = page.getByRole('complementary', { name: 'Sidebar' });
    await expect(sidebar).toContainText('Saltbox UI');
    await expect(sidebar).toContainText(/Saltbox UI\s*\d+\.\d+\.\d+/);
    await expect(sidebar).not.toContainText('master');
    await showAllProblems(page);
    const reboot = page
      .getByRole('region', { name: 'Needs attention' })
      .getByRole('listitem')
      .filter({ hasText: 'A reboot is pending' });
    await expect(reboot).toContainText('Ubuntu updated libc6, linux-image-6.8.0-55-generic');
    await reboot.getByRole('button', { name: 'Restart the server' }).click();
    const question = dialog(page, 'Restart the server now?');
    await expect(question).toContainText('Everything on the server stops for a few minutes');
    await question.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByText('The server is restarting')).toHaveCount(0);
    await reboot.getByRole('button', { name: 'Restart the server' }).click();
    await confirm(page, 'Restart the server now?', 'Restart the server');
    await expect(page.getByRole('status').getByText('The server is restarting')).toBeVisible();
    // From here the page watches for the server to go away and come back.
    await expect(page.getByText('Restart requested. The server goes down in a moment.')).toBeVisible();
  });

  test('waits when the server stops answering and carries on when it is back', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('region', { name: 'Needs attention' })).toBeVisible();
    // What Traefik answers while the daemon behind it is away.
    await page.route('**/api/meta', (route) => route.fulfill({ body: 'Not Found', status: 404 }));
    await expect(page.getByText('Lost contact with the server. Trying again every few seconds.')).toBeVisible({
      timeout: 30_000,
    });
    await page.unroute('**/api/meta');
    await expect(page.getByText(/^The server is back after \d+s$/)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText(/Lost contact with the server/)).toHaveCount(0);
    await expect(page.getByRole('region', { name: 'Needs attention' })).toBeVisible();
  });

  test('puts a failing drive first, says which attribute fails, and can be told to stop', async ({ page }) => {
    await page.goto('/');
    const attention = page.getByRole('region', { name: 'Needs attention' });
    const first = attention.getByRole('listitem').first();
    await expect(first).toContainText('Drive /dev/sdb is failing its health check', { timeout: 20_000 });
    await expect(first).toContainText('WDC WD80EFAX-68KNBN0 · 8.0 TB. Reallocated Sectors Count is 24.');
    await first.getByRole('link', { name: 'Drive health' }).click();
    await expect(page).toHaveURL(/\/health#drives$/);
    const drives = page.getByRole('region', { name: 'Drive health' });
    await expect(drives).toBeInViewport();
    await expect(drives.getByRole('alert')).toContainText('1 of 3 drives is failing');
    const rows = drives.getByRole('list', { name: 'Drives' }).locator('> li');
    await expect(rows).toHaveCount(3);
    const failing = rows.first();
    await expect(failing).toContainText('/dev/sdb');
    await expect(failing).toContainText('Failing Scrutiny’s thresholds');
    await expect(failing).toContainText(
      'Reallocated Sectors Count is 24: drives with this value fail about 14% of the time',
    );
    await expect(failing).toContainText('critical');
    const nvme = rows.filter({ hasText: '/dev/nvme0' });
    await expect(nvme).toContainText('NVMe');
    await expect(nvme).toContainText('Samsung SSD 980 PRO · 1.0 TB');
    await expect(nvme).toContainText('Healthy');
    await expect(nvme).toContainText('34 °C');
    await expect(nvme).toContainText('3.0 years');
    await expect(drives.getByRole('link', { name: 'Open Scrutiny' })).toHaveAttribute(
      'href',
      'https://scrutiny.e2e.example',
    );

    // A drive can fail its check for months: dismissing takes it off Home, not off this card.
    await failing.getByRole('button', { name: 'Dismiss' }).click();
    await expect(failing.getByRole('button', { name: 'Show on Home again' })).toBeVisible();
    await expect(drives).toContainText('1 of 3 drives is failing (dismissed)');
    await page.goto('/');
    await showAllProblems(page);
    await expect(attention).toContainText('A reboot is pending');
    await expect(attention).not.toContainText('is failing its health check');
    await page.goto('/system#drives');
    await page.getByRole('button', { name: 'Show on Home again' }).click();
    await expect(page.getByRole('region', { name: 'Drive health' }).getByRole('alert')).toBeVisible();
  });

  test('replaces a drive: copy, change over, then the old one can come out', async ({ page }) => {
    await page.goto('/storage');
    await page.getByRole('link', { name: 'Replace a drive' }).click();
    await page.getByRole('radio', { name: /Example Red 8TB/ }).check();
    await expect(page.getByRole('radio', { name: /Example Blue 4TB/ })).toBeChecked(); // the only unused one
    await page.getByRole('button', { name: 'Start copying' }).click();
    const dialog = page.getByRole('dialog', { name: 'Replace /mnt/disk1?' });
    await expect(dialog).toContainText('Example Blue 4TB');
    await expect(dialog.getByRole('button', { name: 'Erase and copy' })).toBeDisabled();
    await dialog.getByRole('textbox').fill('DD77');
    await dialog.getByRole('button', { name: 'Erase and copy' }).click();
    await expect(page.getByText('1.7 TB of 3.1 TB copied')).toBeVisible();

    await page.getByRole('button', { name: 'Change over' }).click({ timeout: 20_000 });
    await page.getByRole('dialog').getByRole('button', { name: 'Change over' }).click();
    await expect(page).toHaveURL(/\/activity\//);
    await expect(page.getByText('They match').last()).toBeVisible({ timeout: 20_000 });
    await page.goto('/storage');
    await expect(page.getByText('/mnt/disk1 is on its new drive. The old one can come out.')).toBeVisible();
    await page.getByRole('link', { name: 'See how it is going' }).click();
    await page.getByRole('button', { name: 'The old drive is out' }).click();
    await expect(page.getByRole('button', { name: 'Start copying' })).toBeVisible();
  });

  test('the Doctor reports what it finds on Home and Health, and fixes it after asking', async ({ page }) => {
    const plex = 'Plex advertises 192.168.1.50, but this server is now 192.168.1.34';
    await page.goto('/');
    const attention = page.getByRole('region', { name: 'Needs attention' });
    await showAllProblems(page);
    await expect(attention).toContainText(plex, { timeout: 20_000 });
    await attention.getByRole('listitem').filter({ hasText: plex }).getByRole('link', { name: 'How to fix' }).click();
    await expect(page).toHaveURL(/\/health#doctor$/);
    const doctor = page.getByRole('region', { name: 'Doctor' });
    await expect(doctor).toBeInViewport();
    await expect(doctor.getByRole('article')).toHaveCount(2);

    // Found, with the evidence: nothing to click on a cable, so only a way to dismiss it.
    const slow = doctor.getByRole('article', { name: /The network is running at 100 Mb\/s/ });
    await expect(slow).toContainText('both ends can do 1 Gb/s');
    await expect(slow).toContainText('eth0: linked at 100 Mb/s');
    await expect(slow.getByRole('button')).toHaveCount(1);
    await slow.getByRole('button', { name: 'Dismiss' }).click();
    await expect(doctor.getByRole('article')).toHaveCount(1);
    await doctor.getByText('1 dismissed finding').click();
    await doctor.getByRole('button', { name: 'Show again' }).click();
    await expect(doctor.getByRole('article')).toHaveCount(2);

    // The fix says exactly what it changes before it runs, then runs as a job.
    const address = doctor.getByRole('article', { name: plex });
    await expect(address).toContainText('ADVERTISE_IP=http://192.168.1.50:32400,https://plex.e2e.example:443');
    await address.getByRole('button', { name: 'Advertise 192.168.1.34' }).click();
    const sure = dialog(page, 'Advertise 192.168.1.34?');
    await expect(sure).toContainText('plex_role_lan_ip: 192.168.1.34');
    await expect(sure).toContainText('not forwarded to the internet');
    await sure.getByRole('button', { name: 'Advertise 192.168.1.34' }).click();
    await expect(page.getByRole('status').filter({ hasText: 'The fix is running' })).toBeVisible();
    await expect(doctor.getByRole('article')).toHaveCount(1);
    await expect(address).toHaveCount(0);
    await page.goto('/activity');
    await expect(page.getByText(/install.*plex/i).first()).toBeVisible();
  });

  test('shows each recurring error as its own issue, fixes what it can and lets the rest be dismissed', async ({
    page,
  }) => {
    await page.goto('/');
    const attention = page.getByRole('region', { name: 'Needs attention' });
    await showAllProblems(page);
    await expect(attention).toContainText("An indexer is behind Cloudflare's bot check", { timeout: 20_000 });
    const held = attention.getByRole('listitem').filter({ hasText: 'Autoscan is holding back every scan' });
    await expect(held).toContainText('Autoscan logged it 3 times in the last day.');
    await held.getByRole('link', { name: 'How to fix' }).click();
    await expect(page).toHaveURL(/\/health#problems$/);
    const problems = page.getByRole('region', { name: 'Problems in app logs' });
    await expect(problems).toBeInViewport();
    await expect(problems.getByRole('article')).toHaveCount(3);

    // Known, and nothing the daemon can change: what it means, what to do, where to look.
    const cloudflare = problems.getByRole('article', { name: "An indexer is behind Cloudflare's bot check" });
    await expect(cloudflare).toContainText('Needs fixing');
    await expect(cloudflare).toContainText('Prowlarr · logged once');
    await expect(cloudflare).toContainText('In Prowlarr, add that tag to the indexer.');
    await expect(cloudflare).toContainText('Unable to access example.invalid, blocked by CloudFlare Protection.');
    await expect(cloudflare.getByRole('link', { name: /Open Prowlarr’s log/ })).toHaveAttribute(
      'href',
      '/apps/saltbox/prowlarr?tab=logs',
    );
    await expect(cloudflare.getByRole('button', { name: 'Create the anchor file' })).toHaveCount(0);

    // Not known: said so, and dismissed for good with one click (kept in a list of its own).
    const unexplained = problems.getByRole('article', { name: 'Sonarr keeps logging the same error' });
    await expect(unexplained).toContainText('Unexplained');
    await expect(unexplained).toContainText('Sonarr · logged 4 times');
    await expect(unexplained).toContainText('[Error] ImportService: Import failed for /downloads/Some.Show.S01E03');
    // Claude is asked only after the page says what will be sent, and its answer is marked as its own.
    await unexplained.getByRole('button', { name: 'Ask Claude' }).click();
    const sending = dialog(page, 'Ask Claude about this Sonarr error?');
    await expect(sending).toContainText('about 25 lines of Sonarr’s log around it to Anthropic');
    await expect(sending).toContainText('signed in as seed');
    await sending.getByRole('button', { name: 'Ask Claude' }).click();
    await expect(unexplained).toContainText('Claude’s explanation · reasonably sure');
    await expect(unexplained).toContainText('Sonarr cannot import a finished download.');
    await expect(unexplained).toContainText('It ran nothing on the server and it can be wrong');
    await expect(unexplained.getByRole('button', { name: 'Ask Claude again' })).toBeVisible();

    await unexplained.getByRole('button', { name: 'Dismiss' }).click();
    await expect(problems.getByRole('article')).toHaveCount(2);
    await problems.getByText('1 issue marked fixed or dismissed').click();
    await problems.getByRole('button', { name: 'Show again' }).click();
    await expect(problems.getByRole('article')).toHaveCount(3);

    // Marked fixed: out of the way until the app logs it again, with a way back.
    const prowlarr = problems.getByRole('article', { name: "An indexer is behind Cloudflare's bot check" });
    await prowlarr.getByRole('button', { name: 'Mark fixed' }).click();
    await expect(problems.getByRole('article')).toHaveCount(2);
    await problems.getByText('1 issue marked fixed or dismissed').click();
    await expect(problems).toContainText('marked fixed just now');
    await problems.getByRole('button', { name: 'Show again' }).click();
    await expect(problems.getByRole('article')).toHaveCount(3);

    // Known, and safe to fix here because this server has no cloud storage: one button.
    const anchor = problems.getByRole('article', { name: 'Autoscan is holding back every scan' });
    await expect(anchor).toContainText('This server has no cloud storage set up');
    await expect(anchor).toContainText('mnt/local/mounted.bin, owned by whoever owns');
    await anchor.getByRole('button', { name: 'Create the anchor file' }).click();
    const sure = page.getByRole('dialog', { name: 'Create the anchor file?' });
    await expect(sure).toContainText('mnt/local/mounted.bin');
    await sure.getByRole('button', { name: 'Create the anchor file' }).click();
    await expect(page.getByRole('status').filter({ hasText: 'Fixed' })).toContainText('mnt/local/mounted.bin');
    await expect(problems.getByRole('article')).toHaveCount(2);
    await expect(anchor).toHaveCount(0);
    await page.goto('/');
    await showAllProblems(page);
    await expect(attention).toContainText("An indexer is behind Cloudflare's bot check", { timeout: 20_000 });
    await expect(attention).not.toContainText('Autoscan is holding back every scan');
  });

  test('counts updates the same before and after the apps list arrives, and as the Apps page does', async ({
    page,
  }) => {
    // New images for Traefik and for the Redis the Authelia role runs are updates too. Home once
    // showed them by container name, then dropped them when the apps list loaded.
    let release = (): void => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route('**/api/apps', async (route) => {
      await held;
      await route.continue();
    });
    await page.goto('/');
    await expect(page.getByRole('region', { name: 'Needs attention' })).toBeVisible();
    const updates = page.getByRole('region', { name: 'Updates' });
    // No count until the apps list is in, so it never shows a number it then changes.
    await expect(updates).toHaveCount(0);
    release();
    await expect(updates).toContainText('6 updates available: 4 apps, Saltbox, Saltbox UI', { timeout: 20_000 });
    await expect(updates).not.toContainText('authelia-redis');
    await updates.getByRole('link', { name: 'Review updates' }).click();
    await expect(page).toHaveURL(/\/updates$/);

    await page.goto('/apps?show=updates');
    const list = page.getByRole('list', { name: 'Installed apps' });
    await expect(list.getByRole('listitem')).toHaveCount(4);
    const traefik = list.getByRole('listitem').filter({ hasText: 'Traefik Proxy' });
    await expect(traefik).toContainText('Core');
    await traefik.getByRole('button', { name: 'Update' }).click();
    const warning = dialog(page, 'Update Traefik Proxy?');
    await expect(warning).toContainText('Expect this page to drop for a moment');
    await warning.getByRole('button', { name: 'Cancel' }).click();
  });

  test('shows the VPN, downloads, what is playing and what is coming up', async ({ page }) => {
    await page.goto('/');
    const media = page.getByRole('region', { name: 'Media' });
    await expect(media.getByRole('region', { name: 'VPN' })).toContainText('Protected');
    await expect(media.getByRole('region', { name: 'VPN' })).toContainText('203.0.113.44');
    await expect(media.getByRole('region', { name: 'VPN' })).toContainText('51413');
    await expect(media.getByRole('region', { name: 'Downloads' })).toContainText('12.0 MiB/s');
    await expect(media.getByRole('region', { name: 'Downloads' })).toContainText('Some.Show.S03E04.1080p.WEB');
    await expect(media.getByRole('region', { name: 'Now playing' })).toContainText('Some Show');
    await expect(media.getByRole('region', { name: 'Now playing' })).toContainText('seed on Living Room TV');
    await expect(media.getByRole('region', { name: 'Coming up' })).toContainText('A Film');
  });

  test('fixes an unhealthy app and a stopped one from the attention list', async ({ page }) => {
    await page.goto('/');
    const attention = page.getByRole('region', { name: 'Needs attention' });
    await showAllProblems(page);
    await attention
      .getByRole('listitem')
      .filter({ hasText: 'Prowlarr is unhealthy' })
      .getByRole('button', { name: 'Restart' })
      .click();
    expect(await confirm(page, 'Restart prowlarr?', 'Restart prowlarr')).toContain('unavailable for a few seconds');
    await expect(page.getByRole('status').getByText('prowlarr restarted')).toBeVisible();
    await expect(attention).not.toContainText('Prowlarr is unhealthy');
    await attention
      .getByRole('listitem')
      .filter({ hasText: 'Dozzle is not running' })
      .getByRole('button', { name: 'Start' })
      .click();
    await expect(page.getByRole('status').getByText('dozzle started')).toBeVisible();
    await expect(page.getByRole('heading', { level: 1 })).toContainText(/problems? needs? you|Everything is running/);
    await expect(page.getByText('Dozzle is not running')).toHaveCount(0);
  });

  test('pinned apps stay first, across reloads', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: 'Pin Sonarr' }).click();
    await expect(page.getByRole('button', { name: 'Unpin Sonarr' })).toHaveAttribute('aria-pressed', 'true');
    await page.reload();
    const tiles = page.getByRole('region', { name: 'Your apps' }).getByRole('listitem');
    await expect(tiles.first()).toContainText('Sonarr');
    await page.getByRole('button', { name: 'Unpin Sonarr' }).click();
  });
});

test.describe('navigation and search', () => {
  test('every menu entry opens its page; old links and unknown pages are handled', async ({ page }) => {
    await page.goto('/');
    for (const [name, heading] of [
      ['Updates', 'Updates'],
      ['Activity', 'Activity'],
      ['Installed', 'Apps'],
      ['Discover', 'Apps'],
      ['Library', 'Library'],
      ['Connect apps', 'Connect apps'],
      ['Health', 'Health'],
      ['Storage', 'Storage'],
      ['Network & access', 'Network & access'],
      ['Backups', 'Backups'],
      ['Automation', 'Automation'],
      ['Config files', 'Config files'],
      ['Home', /needs? you|Everything is running/],
    ] as const) {
      await page
        .getByRole('navigation', { name: 'Main' })
        .getByRole('link', { name: new RegExp(`^${name}`) })
        .click();
      await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible();
    }
    await page.goto('/apps/saltbox/sonarr');
    await expect(page.getByRole('heading', { level: 1, name: 'Sonarr' })).toBeVisible();
    await page.goto('/jobs');
    await expect(page).toHaveURL(/\/activity$/);
    // System was split up: its old links land where each part went.
    await page.goto('/system');
    await expect(page).toHaveURL(/\/health$/);
    await page.goto('/system#saltbox-ui');
    await expect(page).toHaveURL(/\/updates#saltbox-ui$/);
    await page.goto('/no/such/page');
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
  });

  test('the command palette finds apps and pages from the keyboard', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Search and commands' });
    await expect(palette).toBeVisible();
    await page.keyboard.type('radarr');
    await expect(palette.getByRole('option').first()).toContainText('Radarr');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { level: 1, name: 'Radarr' })).toBeVisible();
    await page.keyboard.press('/');
    await page.keyboard.type('health');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { level: 1, name: 'Health' })).toBeVisible();
    await page.keyboard.press('Control+k');
    await page.keyboard.press('Escape');
    await expect(palette).toBeHidden();
  });
});

test.describe('apps', () => {
  test('lists installed apps with links, health and updates, and filters them', async ({ page }) => {
    await page.goto('/apps');
    const list = page.getByRole('list', { name: 'Installed apps' });
    const sonarr = list.getByRole('listitem').filter({ hasText: 'Sonarr' });
    await expect(sonarr.getByRole('link', { name: 'Open Sonarr' })).toHaveAttribute(
      'href',
      'https://sonarr.e2e.example',
    );
    await expect(sonarr.getByRole('button', { name: 'Update' })).toBeVisible({ timeout: 20_000 });
    await expect(list.getByRole('listitem').filter({ hasText: 'Radarr' })).toContainText('Up to date');
    await page.getByRole('button', { name: /^Updates/ }).click();
    await expect(list.getByRole('listitem')).toHaveCount(4);
    await page.getByRole('button', { name: /^All/ }).click();
    await page.getByLabel('Filter installed apps').fill('dozzle');
    await expect(list.getByRole('listitem')).toHaveCount(1);
  });

  test('cancelling the confirmation starts nothing', async ({ page }) => {
    await page.goto('/apps');
    const before = ((await (await page.request.get('/api/jobs')).json()) as { jobs: unknown[] }).jobs.length;
    const sonarr = page
      .getByRole('list', { name: 'Installed apps' })
      .getByRole('listitem')
      .filter({ hasText: 'Sonarr' });
    await sonarr.getByRole('button', { name: 'Update' }).click({ timeout: 20_000 });
    await dialog(page, 'Update Sonarr?').getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog(page, 'Update Sonarr?')).toBeHidden();
    await expect(page).toHaveURL(/\/apps$/);
    const after = ((await (await page.request.get('/api/jobs')).json()) as { jobs: unknown[] }).jobs.length;
    expect(after).toBe(before);
  });

  test('an app with an update shows what it brings, from its release notes', async ({ page }) => {
    await page.goto('/apps/saltbox/sonarr');
    const notes = page.getByRole('region', { name: "What's new" });
    await expect(notes.getByText('4.0.11.2680', { exact: true })).toBeVisible();
    await expect(notes).toContainText('- Fixed: Season pack imports\n- New: Faster RSS sync');
    await expect(notes).not.toContainText('Beta: not part of this update');
    await expect(notes.getByRole('link', { name: '4.0.11.2680 on GitHub ↗' })).toHaveAttribute(
      'href',
      'https://github.com/Sonarr/Sonarr/releases/tag/v4.0.11.2680',
    );
    // No update waiting, no notes asked for.
    await page.goto('/apps/saltbox/radarr');
    await expect(page.getByRole('heading', { level: 1 })).toContainText('Radarr');
    await expect(page.getByRole('region', { name: "What's new" })).toHaveCount(0);
  });

  test('updating one app runs its tag and shows the outcome', async ({ page }) => {
    await page.goto('/apps');
    const sonarr = page
      .getByRole('list', { name: 'Installed apps' })
      .getByRole('listitem')
      .filter({ hasText: 'Sonarr' });
    await sonarr.getByRole('button', { name: 'Update' }).click({ timeout: 20_000 });
    await confirm(page, 'Update Sonarr?', 'Update Sonarr');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('sb install sonarr');
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByText(/12 tasks ok, 1 changed/)).toBeVisible();
  });

  test('updating Gluetun says it rebuilds what runs inside it, and does', async ({ page }) => {
    await page.goto('/apps/saltbox/gluetun');
    await page.getByRole('button', { name: 'Update' }).click({ timeout: 20_000 });
    expect(await confirm(page, 'Update Gluetun?', 'Update Gluetun')).toContain('qBittorrent');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('sb install gluetun,qbittorrent');
    expect(await jobOutcome(page)).toBe('succeeded');
  });

  test('installs an app from the catalog', async ({ page }) => {
    await page.goto('/apps/discover');
    await page.getByLabel('Search the catalog').fill('jellyfin');
    const entry = page
      .getByRole('list', { name: 'Catalog' })
      .getByRole('listitem')
      .filter({ has: page.getByRole('link', { exact: true, name: 'Jellyfin' }) });
    await entry.getByRole('button', { name: 'Install' }).click();
    expect(await confirm(page, 'Install Jellyfin?', 'Install Jellyfin')).toContain('sb install jellyfin');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('sb install jellyfin');
    expect(await jobOutcome(page)).toBe('succeeded');
  });

  test('an app page reads logs, stops and starts the container, and edits overrides', async ({ page }) => {
    await page.goto('/apps/saltbox/radarr');
    await page.getByRole('tab', { name: 'Logs' }).click();
    const log = page.getByRole('log', { name: 'radarr log' });
    await expect(log).toContainText('e2e log line 40');
    await page.getByLabel('Filter log lines').fill('WARN');
    await expect(log.getByText(/WARN/)).toHaveCount(3);

    await page.getByRole('tab', { name: 'Overview' }).click();
    await page.getByRole('button', { name: 'Stop' }).click();
    await confirm(page, 'Stop radarr?', 'Stop radarr');
    await expect(page.getByRole('status').getByText('radarr stopped')).toBeVisible();
    await expect(page.getByRole('row', { name: /radarr/ })).toContainText('Stopped');
    await page
      .getByRole('row', { name: /radarr/ })
      .getByRole('button', { name: 'Start' })
      .click();
    await expect(page.getByRole('row', { name: /radarr/ })).toContainText('Running');

    await page.getByRole('tab', { name: 'Settings' }).click();
    await page.getByLabel('Override key').fill('radarr_role_e2e_setting');
    await page.getByLabel('Override value').fill('on');
    await page.getByRole('button', { name: 'Set' }).click();
    const row = page.getByRole('row', { name: /radarr_role_e2e_setting/ });
    await expect(row).toContainText('on');
    await row.getByRole('button', { name: 'Remove' }).click();
    await expect(row).toHaveCount(0);
  });
});

test.describe('activity', () => {
  test('a failing playbook says where it failed and offers a re-run', async ({ page }) => {
    await page.goto('/activity');
    await page.getByText('Run an sb command').click();
    await page.getByLabel('Tags', { exact: true }).fill('e2e-fail');
    await page.getByRole('button', { name: 'sb install' }).click();
    expect(await jobOutcome(page)).toBe('failed');
    await expect(page.getByRole('alert')).toContainText('e2e failure');
    await page.getByRole('button', { name: 'Show it in the log' }).click();
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('fatal: [localhost]: FAILED!');
    await expect(page.getByRole('button', { name: 'Run again' })).toBeEnabled();
    await page.goto('/activity');
    await page.getByRole('button', { name: /^Failed/ }).click();
    await expect(page.getByRole('list', { name: 'Jobs' }).getByRole('link').first()).toContainText('e2e-fail');
  });

  test('a running job shows everywhere, blocks a second one, and can be cancelled', async ({ page }) => {
    await page.goto('/activity');
    await page.getByText('Run an sb command').click();
    await page.getByLabel('Tags', { exact: true }).fill('e2e-slow');
    await page.getByRole('button', { name: 'sb install' }).click();
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('TASK [e2e-slow : wait]', {
      timeout: 10_000,
    });
    await expect(page.getByRole('link', { name: /Running sb install e2e-slow/ })).toBeVisible();
    const second = await page.request.post('/api/jobs', { data: { kind: 'install', tags: ['sonarr'] } });
    expect(second.status()).toBe(409);
    await page.getByRole('button', { name: 'Cancel' }).click();
    await confirm(page, 'Cancel this job?', 'Cancel the job');
    expect(await jobOutcome(page)).toBe('cancelled');
    await expect(page.getByRole('status').getByText(/sb install e2e-slow interrupted/)).toBeVisible();
  });

  test('sb update shows its announcements and waits to be told about migrations', async ({ page }) => {
    await page.goto('/updates');
    await expect(page.getByText(/^Saltbox at \w{7} → \w{7}$/)).toBeVisible({ timeout: 20_000 });
    await page.getByRole('button', { name: 'Run sb update' }).click();
    expect(await confirm(page, 'Update Saltbox?', 'Run sb update')).toContain('waits for you');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('sb update --verbose --keep-branch');

    // sb stops at "Run all migration tags? (y/n)". The page asks instead, and nothing is typed for you.
    const question = page.getByRole('alert').filter({ hasText: 'waiting for your answer' });
    await expect(question).toBeVisible({ timeout: 20_000 });
    await expect(question.getByRole('row', { name: 'Saltbox e2e-migration 2031-01-01' })).toBeVisible();
    await expect(page.getByRole('link', { name: /sb update .* is waiting for your answer/ })).toBeVisible();
    const announcements = page.getByRole('region', { name: 'Announcements from this update' });
    await expect(announcements).toContainText('Test migration');
    await expect(announcements).toContainText('Something moved, and existing installs need a migration.');
    const log = page.getByRole('log', { name: 'Job log' });
    await expect(log).toContainText('1  Saltbox   e2e-migration   2031-01-01');
    await expect(log).not.toContainText('Validating Saltbox configuration');

    await question.getByRole('button', { name: 'Run the migrations' }).click();
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(question).toBeHidden();
    await expect(log).toContainText('Run all migration tags? (y/n): y');
    await expect(log).toContainText("Running migration 'e2e-migration' for Saltbox repository");
    await expect(log).toContainText('== Saltbox announcement, 2031-01-01: Test migration ==');
    await expect(announcements).toContainText('Test migration'); // kept with the finished job
  });
});

test.describe('system and setup', () => {
  test('shows storage, mounts and services', async ({ page }) => {
    await page.goto('/storage');
    await expect(page.getByRole('region', { name: 'Disks' }).getByRole('meter').first()).toBeVisible();
    await expect(page.getByRole('region', { name: 'Mounts' })).toBeVisible();
    await page.goto('/health');
    await expect(page.getByRole('region', { name: 'Saltbox services' })).toBeVisible();
  });

  test('adds a drive once its serial number is typed, and never offers one in use', async ({ page }) => {
    await page.goto('/storage');
    await expect(page.getByRole('region', { name: 'Fast drives' })).toContainText('/mnt/fast');
    await page.getByRole('link', { name: 'Add a drive' }).click();
    const card = page.getByRole('region', { name: 'Unused drives' });
    await expect(card.getByRole('radio', { name: /Example Blue 4TB/ })).toBeChecked();
    await expect(card.getByRole('radio', { name: /Example Red 8TB/ })).toHaveCount(0);
    await card.getByRole('button', { name: 'Add this drive' }).click();
    const sure = dialog(page, 'Erase this drive?');
    await expect(sure).toContainText('Everything on it is erased for good: ntfs "Old"');
    const erase = sure.getByRole('button', { name: 'Erase and add it' });
    await expect(erase).toBeDisabled();
    await sure.getByRole('textbox').fill('dd77');
    await erase.click();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Add a drive');
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('--disk=/dev/sdd');
    await expect(page.getByRole('button', { name: 'Run again' })).toHaveCount(0);
  });

  test('shows resource use, Tailscale and backups, and backs up on request', async ({ page }) => {
    await page.goto('/health');
    // Busiest first to begin with; any column sorts, and the rest of the containers are a click away.
    const use = page.getByRole('table', { name: 'Container resource use' });
    await expect(use.getByRole('row').nth(1)).toContainText('plex');
    await expect(use.getByRole('row').nth(1)).toContainText('31.5%');
    await expect(use.getByRole('row')).toHaveCount(9);
    await use.getByRole('button', { name: 'Container' }).click();
    await expect(use.getByRole('row').nth(1)).toContainText('authelia');
    await use.getByRole('button', { name: 'Memory' }).click();
    await expect(use.getByRole('row').nth(1)).toContainText('plex');
    await page.getByRole('button', { name: /^Show all \d+ containers$/ }).click();
    expect(await use.getByRole('row').count()).toBeGreaterThan(9);
    await page.goto('/network');
    const tailscale = page.getByRole('region', { name: 'Tailscale' });
    await expect(tailscale).toContainText('Connected');
    await expect(tailscale).toContainText('ssh seed@saltbox');
    await page.goto('/backups');
    const backups = page.getByRole('region', { name: 'Backups' });
    await expect(backups).toContainText('weekly');
    await backups.getByRole('button', { name: 'Back up now' }).click();
    expect(await confirm(page, 'Back up Saltbox now?', 'Back up now')).toContain('stops your apps');
    await expect(page.getByRole('status').getByText('Backup started')).toBeVisible();
    await page.getByRole('status').getByRole('link', { name: 'Watch the log' }).click();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('sb install backup');
    expect(await jobOutcome(page)).toBe('succeeded');
  });

  test('opens the web app over Tailscale and closes it again', async ({ page }) => {
    await page.goto('/network');
    const tailscale = page.getByRole('region', { name: 'Tailscale' });
    await tailscale.getByRole('button', { name: 'Turn on' }).click();
    expect(await confirm(page, 'Open the web app over Tailscale?', 'Turn on')).toContain('owner@example.com');
    await expect(tailscale.getByRole('link', { name: 'https://saltbox.tail-e2e.ts.net:8443/' })).toBeVisible();
    await tailscale.getByRole('button', { name: 'Turn off' }).click();
    await expect(tailscale.getByRole('button', { name: 'Turn on' })).toBeVisible();
  });

  test('an app page shows what its container uses', async ({ page }) => {
    await page.goto('/apps/saltbox/plex');
    await expect(page.getByRole('row', { name: /plex/ })).toContainText('31.5% CPU');
  });

  test('sets up a 4K Radarr after saying what it changes, as a job', async ({ page }) => {
    await page.goto('/library/4k');
    const card = page.getByRole('region', { name: '4K copies' });
    await expect(card).toContainText('/mnt/unionfs/Media/Movies-4K');
    await card.getByRole('button', { name: 'Set up Radarr 4K' }).click();
    const sure = dialog(page, 'Set up a 4K Radarr?');
    await expect(sure).toContainText('Adds radarr4k to radarr_instances in your Saltbox inventory');
    await sure.getByRole('button', { name: 'Set up Radarr 4K' }).click();
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('install radarr');
    await page.goto('/config/inventory');
    await expect(page.getByLabel('File contents')).toContainText('radarr4k');
  });

  test('sets up a Sonarr for anime after saying what it changes, as a job', async ({ page }) => {
    await page.goto('/library/anime');
    const card = page.getByRole('region', { name: 'Anime' });
    await expect(card).toContainText('/mnt/unionfs/Media/Anime');
    await card.getByRole('button', { name: 'Set up Sonarr Anime' }).click();
    const sure = dialog(page, 'Set up a Sonarr for anime?');
    await expect(sure).toContainText('Adds sonarranime to sonarr_instances in your Saltbox inventory');
    await sure.getByRole('button', { name: 'Set up Sonarr Anime' }).click();
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('install sonarr');
    await page.goto('/config/inventory');
    await expect(page.getByLabel('File contents')).toContainText('sonarranime');
  });

  test('sets up Recyclarr profiles and syncs them', async ({ page }) => {
    await page.goto('/library/profiles');
    const card = page.getByRole('region', { name: 'Quality profiles' });
    await expect(card.getByRole('checkbox', { name: /WEB-1080p/ })).toBeChecked();
    await expect(card.getByRole('button', { name: 'Sync now' })).toBeDisabled(); // nothing saved yet
    await card.getByRole('checkbox', { name: /UHD Bluray \+ WEB/ }).check();
    await card.getByRole('button', { name: 'Save profiles' }).click();
    await expect(page.getByRole('status').getByText('Profiles saved')).toBeVisible();
    await expect(card.getByRole('button', { name: 'Save profiles' })).toBeDisabled();
    await card.getByRole('button', { name: 'Preview changes' }).click();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('docker exec recyclarr recyclarr sync --preview');
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText('Created 42 New Custom Formats (preview)');
    await page.goto('/library/profiles');
    await expect(page.getByRole('region', { name: 'Quality profiles' })).toContainText('Last run:');
    await expect(
      page.getByRole('region', { name: 'Quality profiles' }).getByRole('checkbox', { name: /UHD Bluray/ }),
    ).toBeChecked();

    // A sync creates profiles and moves nothing: the card says what uses what, and offers to move it.
    const quality = page.getByRole('region', { name: 'Quality profiles' });
    await expect(quality).toContainText('Sonarr 5 series: 3 on HD-1080p, 2 on Any');
    await expect(quality).toContainText('Nothing uses WEB-1080p yet.');
    await expect(quality).toContainText('HD Bluray + WEB is not in Radarr yet.');
    await expect(quality.getByRole('button', { name: /Move all films/ })).toHaveCount(0);
    await quality.getByRole('button', { name: 'Move all series to WEB-1080p' }).click();
    expect(await confirm(page, 'Use WEB-1080p for everything in Sonarr?', 'Move 5 series')).toContain(
      'Nothing is downloaded now.',
    );
    await expect(page.getByRole('status').getByText('5 series in Sonarr now use WEB-1080p')).toBeVisible();
    await expect(quality).toContainText('Everything uses WEB-1080p.');
    await expect(quality.getByRole('button', { name: /Move all series/ })).toHaveCount(0);
  });

  test('shows finished torrents that keep seeding and sets the limits that stop them', async ({ page }) => {
    await page.goto('/');
    const downloads = page.getByRole('region', { name: 'Media' }).getByRole('region', { name: 'Downloads' });
    const line = downloads.getByRole('link', { name: /seeding/ });
    await expect(line).toHaveText('3 seeding (16.0 GiB) · no limit set');
    await line.click();
    await expect(page).toHaveURL(/\/library\/seeding$/);
    const seeding = page.getByRole('region', { name: 'Seeding' });
    await expect(seeding).toContainText('3 torrents (16.0 GiB), the longest for 40 days');
    await expect(seeding).toContainText('Stopped, still in qBittorrent1 torrent (6.0 GiB)');
    await expect(seeding).toContainText('No seeding limit is set');
    const save = seeding.getByRole('button', { name: 'Save limits' });
    await expect(save).toBeDisabled();
    await seeding.getByRole('checkbox', { name: /share ratio/ }).check();
    await seeding.getByRole('textbox', { name: 'Share ratio' }).fill('2');
    await seeding.getByRole('checkbox', { name: /after seeding/ }).check();
    await seeding.getByRole('textbox', { name: 'Days of seeding' }).fill('14');
    await save.click();
    await expect(page.getByRole('status').getByText('Seeding limits saved')).toBeVisible();
    await expect(seeding).not.toContainText('No seeding limit is set');

    await page.reload();
    await expect(
      page.getByRole('region', { name: 'Seeding' }).getByRole('textbox', { name: 'Share ratio' }),
    ).toHaveValue('2');
    const saved = (await (await page.request.get('/api/seeding')).json()) as { limits: unknown; unlimited: boolean };
    expect(saved.limits).toEqual({ action: 'stop', days: 14, inactive_days: null, ratio: 2 });
    expect(saved.unlimited).toBe(false);
    // Leave the box as it was found.
    await page.request.put('/api/seeding', { data: { days: null, ratio: null } });
  });

  test('Connect apps lists every check per app without failing as a whole', async ({ page }) => {
    await page.goto('/connect');
    // Quality profiles, disc images and seeding live on the Library page now.
    await expect(page.getByRole('region', { name: 'Quality profiles' })).toHaveCount(0);
    await expect(page.getByRole('region', { name: 'qBittorrent' })).toContainText('Login');
    await expect(page.getByRole('region', { name: 'Sonarr' })).toBeVisible();
    await page.getByRole('button', { name: 'Check again' }).click();
    await expect(page.getByRole('region', { name: 'Plex' })).toContainText('Movies library');
  });
});

test.describe('secrets', () => {
  const KEY = 'e2e-wireguard-private-key=';
  const PASSWORD = 'password12345678';

  test('config files hide secrets until asked, and saving keeps them', async ({ page }) => {
    await page.goto('/config/accounts');
    const editor = page.getByLabel('File contents');
    await expect(editor).toContainText('pass: \u2039hidden:user.pass\u203a');
    expect(await page.content()).not.toContain(PASSWORD);
    await expect(page.getByText(/hidden as/)).toBeVisible();

    await page.goto('/config/inventory');
    await expect(page.getByLabel('File contents')).toContainText(
      '\u2039hidden:gluetun_role_docker_envs_custom.WIREGUARD_PRIVATE_KEY\u203a',
    );
    expect(await page.content()).not.toContain(KEY);
    const text = await page.getByLabel('File contents').inputValue();
    await page.getByLabel('File contents').fill(text.replace('protonvpn', 'mullvad'));
    await page.getByRole('button', { name: 'Save' }).click();
    await expect(page.getByText('unsaved changes')).toHaveCount(0);
    await page.getByRole('button', { name: 'Show secrets' }).click();
    await expect(page.getByLabel('File contents')).toContainText(KEY);
    await expect(page.getByLabel('File contents')).toContainText('mullvad');
    await page.getByRole('button', { name: 'Hide secrets' }).click();
    await expect(page.getByLabel('File contents')).not.toContainText(KEY);
  });

  test('app overrides hide secret values', async ({ page }) => {
    await page.goto('/apps/saltbox/gluetun?tab=settings');
    await expect(page.getByText('Passwords, tokens and keys are hidden.')).toBeVisible();
    expect(await page.content()).not.toContain(KEY);
    await page.getByRole('button', { name: 'Show secrets' }).click();
    const overrides = page.getByRole('region', { name: 'Your overrides' });
    await expect(overrides.getByRole('row', { name: /gluetun_role_docker_envs_custom/ })).toContainText(KEY);
  });

  test('an app without a config folder still counts as installed', async ({ page }) => {
    await page.goto('/apps');
    await expect(page.getByRole('list', { name: 'Installed apps' })).toContainText('Autoheal');
  });
});

test.describe('automation', () => {
  test('saves alert settings, hides the URL and sends a test', async ({ page }) => {
    await page.goto('/automation');
    const alerts = page.getByRole('region', { exact: true, name: 'Alerts' });
    await alerts.getByLabel('Send alerts').check();
    await alerts.getByLabel('Send to (Apprise URL)').fill('ntfy://e2e-secret-topic');
    await alerts.getByLabel('A disk is over 90% full').uncheck();
    await alerts.getByRole('button', { name: 'Save' }).click();
    await expect(page.getByRole('status').getByText('Alert settings saved')).toBeVisible();
    await page.reload();
    await expect(page.getByRole('region', { exact: true, name: 'Alerts' })).toContainText('\u2039hidden\u203a');
    expect(await page.content()).not.toContain('e2e-secret-topic');
    await expect(
      page.getByRole('region', { exact: true, name: 'Alerts' }).getByLabel('A disk is over 90% full'),
    ).not.toBeChecked();
    await page
      .getByRole('region', { exact: true, name: 'Alerts' })
      .getByRole('button', { name: 'Send a test alert' })
      .click();
    await expect(page.getByRole('status').getByText('Test alert sent')).toBeVisible();
  });

  test('runs maintenance now, skipping excluded apps', async ({ page }) => {
    await page.goto('/automation');
    const maintenance = page.getByRole('region', { name: 'Nightly maintenance' });
    await maintenance.getByLabel('Run every night').check();
    await maintenance.getByLabel('Gluetun').check();
    await maintenance.getByRole('button', { name: 'Save' }).click();
    await expect(page.getByRole('status').getByText('Maintenance settings saved')).toBeVisible();
    await expect(maintenance).toContainText('Next run');
    await page.reload();
    await page.getByRole('region', { name: 'Nightly maintenance' }).getByRole('button', { name: 'Run now' }).click();
    await confirm(page, 'Run maintenance now?', 'Run maintenance');
    await expect(page.getByRole('status').getByText('Maintenance started')).toBeVisible();
    await expect(async () => {
      await page.reload();
      await expect(page.getByRole('region', { name: 'Nightly maintenance' })).toContainText('succeeded', {
        timeout: 1_000,
      });
    }).toPass({ timeout: 30_000 });
    const last = page.getByRole('region', { name: 'Nightly maintenance' });
    await expect(last.getByRole('link', { name: /update Authelia, Sonarr, Traefik Proxy/ })).toBeVisible();
    await expect(last).not.toContainText('update Gluetun');
  });
});

test.describe('config', () => {
  test('edits, reverts and validates config files', async ({ page }) => {
    await page.goto('/config');
    await expect(page).toHaveURL(/\/config\/accounts$/);
    const editor = page.getByLabel('File contents');
    await expect(editor).toContainText('user:');
    const original = await editor.inputValue();
    await editor.fill(`${original}\n# e2e edit\n`);
    await expect(page.getByText('unsaved changes')).toBeVisible();
    await page.getByRole('button', { name: 'Revert' }).click();
    await expect(editor).toHaveValue(original);
    await page.getByRole('button', { name: 'Validate all' }).click();
    await expect(page.getByText(/errors? across all files|No validation errors/)).toBeVisible();
  });

  test('saves the inventory with Ctrl+S and refuses invalid YAML', async ({ page }) => {
    await page.goto('/config/inventory');
    const editor = page.getByLabel('File contents');
    await editor.fill('---\nsonarr_role_e2e: "yes"\n');
    await editor.press('Control+s');
    await expect(page.getByText('No validation issues.')).toBeVisible();
    await expect(page.getByText('unsaved changes')).toHaveCount(0);
    await editor.fill('---\nbroken: [unclosed\n');
    await page.getByRole('button', { name: 'Save' }).click();
    await expect(page.getByText(/Save failed/)).toBeVisible();
    await page.goto('/config/inventory');
    await expect(page.getByLabel('File contents')).toHaveValue('---\nsonarr_role_e2e: "yes"\n');
  });
});

test.describe('uninstall', () => {
  test('refuses what other things need, and removes an app with its settings when asked', async ({ page }) => {
    await page.goto('/apps/saltbox/traefik');
    await expect(page.getByRole('button', { name: 'Reinstall' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Uninstall' })).toHaveCount(0);

    await page.goto('/apps/saltbox/gluetun');
    await page.getByRole('button', { name: 'Uninstall' }).click();
    const refused = page.getByRole('status').filter({ hasText: 'Gluetun cannot be uninstalled yet' });
    await expect(refused).toContainText("qbittorrent runs inside gluetun's network");

    await page.goto('/apps/saltbox/lidarr');
    await page.getByRole('button', { name: 'Uninstall' }).click();
    const question = dialog(page, 'Uninstall Lidarr?');
    await expect(question).toContainText('Stops and removes the container lidarr');
    await expect(question).toContainText('installing it again later brings it back as it was');
    await question.getByRole('checkbox', { name: /Also delete its settings and database/ }).check();
    await expect(question).toContainText('Installing it again later starts from scratch.');
    await question.getByRole('button', { name: 'Uninstall Lidarr' }).click();
    await expect(page.getByRole('status').getByText('Lidarr uninstalled')).toBeVisible();
    await expect(page).toHaveURL(/\/apps$/);
    const list = page.getByRole('list', { name: 'Installed apps' });
    await expect(list.getByRole('listitem').filter({ hasText: 'Sonarr' })).toBeVisible();
    await expect(list.getByRole('listitem').filter({ hasText: 'Lidarr' })).toHaveCount(0);
    const plan = (await (await page.request.get('/api/apps/saltbox/lidarr/uninstall')).json()) as {
      containers: string[];
      folders: string[];
    };
    expect(plan.containers).toEqual([]);
    expect(plan.folders).toEqual([]);
  });
});

test.describe('updating Saltbox UI itself', () => {
  test('offers the update on Home, runs it as a job with a log, and then has nothing newer', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('region', { name: 'Updates' })).toContainText('Saltbox UI', { timeout: 20_000 });

    // A mark beside the version in the sidebar says so on every page, and leads to the update.
    const sidebar = page.getByRole('complementary', { name: 'Sidebar' });
    await sidebar.getByRole('link', { name: 'Update available. New commits are available (2222222).' }).click();
    await expect(page).toHaveURL(/\/updates#saltbox-ui$/);
    const card = page.getByRole('region', { name: 'Saltbox UI version' });
    await expect(card).toBeInViewport();
    await expect(card).toContainText(/\d+\.\d+\.\d+, running from a source checkout at 1111111/);
    await card.getByRole('button', { name: 'Update Saltbox UI' }).click();
    expect(await confirm(page, 'Update Saltbox UI?', 'Update Saltbox UI')).toContain('reloads by itself');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Update Saltbox UI');
    expect(await jobOutcome(page)).toBe('succeeded');
    await expect(page.getByRole('log', { name: 'Job log' })).toContainText(
      'Updated from 1111111 to 2222222. The daemon restarts now.',
    );

    await page.goto('/updates');
    const after = page.getByRole('region', { name: 'Saltbox UI version' });
    await expect(after).toContainText('Up to date.');
    await expect(after.getByRole('button', { name: 'Update Saltbox UI' })).toBeDisabled();
    await page.goto('/');
    await expect(page.getByRole('region', { name: 'Needs attention' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Updates' })).toContainText('Saltbox', { timeout: 20_000 });
    await expect(page.getByRole('region', { name: 'Updates' })).not.toContainText('Saltbox UI');
    await expect(
      page.getByRole('complementary', { name: 'Sidebar' }).getByRole('link', { name: /Update available/ }),
    ).toHaveCount(0);
  });
});
