import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Drives, DriveSwap, PhysicalDisk } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { copyTimeLeft, ReplaceDrivePage } from './replace-drive-page';
import { swapSummary } from './swap-note';

const OLD: PhysicalDisk = {
  code: 'OLD1',
  contents: [],
  fingerprint: 'a'.repeat(32),
  free_to_use: false,
  kind: 'HDD',
  model: 'Example Old 4TB',
  name: 'sdb',
  note: 'In the pool',
  path: '/dev/sdb',
  serial: 'SER-OLD1',
  size: 4e12,
  state: 'pool',
  usb: false,
};
const NEW: PhysicalDisk = {
  ...OLD,
  code: 'NEW2',
  contents: ['ntfs "Backup" (8.0 TB)'],
  fingerprint: 'b'.repeat(32),
  free_to_use: true,
  model: 'Example New 8TB',
  path: '/dev/sdd',
  serial: 'SER-NEW2',
  size: 8e12,
  state: 'data',
};
const DRIVES: Drives = {
  disks: [OLD, NEW],
  fast: [],
  pool: '/mnt/local',
  replaceable: [{ mount: '/mnt/disk2', path: '/dev/sdb', used: 3e12 }],
  targets: { fast: '/mnt/fast', pool: '/mnt/disk4' },
};
const SWAP: DriveSwap = {
  active: true,
  copied: 1e12,
  mount: '/mnt/disk2',
  new: NEW,
  old: OLD,
  phase: 'copying',
  speed: 2e8,
  total: 3e12,
};
const JOBS = { busy: false, current: null, jobs: [], lock: null };
const HEALTH = { drives: [{ healthy: false, id: 'x', serial: 'SER-OLD1' }], error: null, installed: true };

function show(swap: DriveSwap | null, more: Record<string, unknown> = {}): ReturnType<typeof stubApi> {
  const api = stubApi({ '/disks': DRIVES, '/disks/swap': { swap }, '/drives': HEALTH, '/jobs': JOBS, ...more });
  renderAt(<ReplaceDrivePage />);
  return api;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('ReplaceDrivePage', () => {
  it('picks the failing drive, and erases the new one only once its serial number is typed', async () => {
    const api = show(null, { 'POST /disks/swap': { swap: SWAP } });
    await waitFor(() => expect(screen.getByRole('radio', { name: /Example Old 4TB/ })).toBeChecked());
    expect(await screen.findByText('Scrutiny says it is failing')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Start copying' }));
    const dialog = await screen.findByRole('dialog', { name: 'Replace /mnt/disk2?' });
    expect(dialog).toHaveTextContent('The new drive is erased: Example New 8TB');
    expect(dialog).toHaveTextContent('The old drive is only read');
    const start = within(dialog).getByRole('button', { name: 'Erase and copy' });
    expect(start).toBeDisabled();
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'NEW2' } });
    fireEvent.click(start);
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/disks/swap',
        expect.objectContaining({
          body: JSON.stringify({ erase: 'NEW2', fingerprint: NEW.fingerprint, mount: '/mnt/disk2', path: '/dev/sdd' }),
        }),
      ),
    );
  });

  it('shows how far the copy is, and offers no change-over yet', async () => {
    show(SWAP);
    expect(await screen.findByText('Step 1 of 3: Copy to the new drive')).toBeInTheDocument();
    expect(screen.getByText('1 TB of 3 TB copied, about 2 h 47 min left')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Change over' })).toBeNull();
    expect(copyTimeLeft({ ...SWAP, speed: 0 })).toBeNull();
  });

  it('carries on a copy that stopped', async () => {
    const swap = { ...SWAP, active: false, error: 'the copy stopped: no space left' };
    const api = show(swap, { 'POST /disks/swap/step': { job: null, swap: SWAP } });
    fireEvent.click(await screen.findByRole('button', { name: 'Carry on copying' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/disks/swap/step',
        expect.objectContaining({ body: JSON.stringify({ step: 'again' }) }),
      ),
    );
    expect(swapSummary(swap)).toContain('needs you');
  });

  it('says what stops before changing over, and names the files that would be missing', async () => {
    const swap: DriveSwap = {
      ...SWAP,
      active: false,
      error: '1 files could not be copied',
      missing: ['Media/Movies/broken.mkv'],
      missing_count: 1,
      phase: 'copied',
    };
    const job = { command: [], command_line: 'python', id: 's1', kind: 'diskswap', status: 'running', tags: [] };
    const api = show(swap, { 'POST /disks/swap/step': { job, swap } });
    fireEvent.click(await screen.findByRole('button', { name: 'Change over without it' }));
    expect(screen.getByText('Media/Movies/broken.mkv')).toBeInTheDocument();
    const dialog = await screen.findByRole('dialog', { name: 'Change /mnt/disk2 over to the new drive?' });
    expect(dialog).toHaveTextContent('Anything playing stops too');
    expect(dialog).toHaveTextContent('1 file will be missing afterwards');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Change over without them' }));
    expect(await screen.findByText('job page')).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith(
      '/api/disks/swap/step',
      expect.objectContaining({ body: JSON.stringify({ accept_missing: true, step: 'finish' }) }),
    );
  });

  it('says when the old drive can come out', async () => {
    show({ ...SWAP, active: false, phase: 'done' });
    expect(await screen.findByText('Step 3 of 3: Take the old drive out')).toBeInTheDocument();
    expect(screen.getByText(/Turn the server off before taking it out/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'The old drive is out' })).toBeEnabled();
  });
});
