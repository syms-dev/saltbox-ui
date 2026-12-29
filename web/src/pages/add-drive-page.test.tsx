import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Drives, PhysicalDisk } from '../api/types';
import { canRunAgain } from '../components/shell';
import { renderAt, stubApi } from '../test-utils';
import { AddDrivePage, driveLine, suggestedUse } from './add-drive-page';
import { FastDrivesCard } from './fast-drives-card';

const NEW: PhysicalDisk = {
  code: '9XYZ',
  contents: [],
  fingerprint: 'a'.repeat(32),
  free_to_use: true,
  kind: 'HDD',
  model: 'Example Red 4TB',
  name: 'sdd',
  note: '',
  path: '/dev/sdd',
  serial: 'WD-0009XYZ',
  size: 4_000_787_030_016,
  state: 'blank',
  usb: false,
};
const OLD: PhysicalDisk = { ...NEW, contents: ['ntfs "Backup" (4.0 TB)'], state: 'data' };
const SYSTEM: PhysicalDisk = {
  ...NEW,
  free_to_use: false,
  kind: 'NVMe',
  model: 'Example SSD',
  note: 'The server runs from it',
  path: '/dev/nvme0n1',
  state: 'system',
};
const drives = (...disks: PhysicalDisk[]): Drives => ({
  disks: [SYSTEM, ...disks],
  fast: [],
  pool: '/mnt/local',
  replaceable: [],
  targets: { fast: '/mnt/fast', pool: '/mnt/disk4' },
});
const JOBS = { busy: false, current: null, jobs: [], lock: null };
const JOB = { command: [], command_line: 'python', id: 'd1', kind: 'disk', status: 'running', tags: [] };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('AddDrivePage', () => {
  it('adds an empty drive after naming it, and offers no drive in use', async () => {
    const api = stubApi({ '/disks': drives(NEW), '/jobs': JOBS, 'POST /disks/add': JOB });
    renderAt(<AddDrivePage />);
    expect(await screen.findByRole('radio', { name: /Example Red 4TB/ })).toBeChecked();
    expect(screen.queryByRole('radio', { name: /Example SSD/ })).toBeNull();
    expect(screen.getByRole('radio', { name: /More room for films/ })).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Add this drive' }));
    const dialog = await screen.findByRole('dialog', { name: 'Format this drive?' });
    expect(dialog).toHaveTextContent('Example Red 4TB');
    expect(dialog).toHaveTextContent('serial ending 9XYZ');
    expect(dialog).toHaveTextContent('/mnt/disk4');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Format and add it' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/disks/add',
        expect.objectContaining({
          body: JSON.stringify({
            erase: '',
            fingerprint: NEW.fingerprint,
            path: '/dev/sdd',
            target: '/mnt/disk4',
            use: 'pool',
          }),
        }),
      ),
    );
  });

  it('erases a drive with something on it only once its serial number is typed', async () => {
    const api = stubApi({ '/disks': drives(OLD), '/jobs': JOBS, 'POST /disks/add': JOB });
    renderAt(<AddDrivePage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add this drive' }));
    const dialog = await screen.findByRole('dialog', { name: 'Erase this drive?' });
    expect(dialog).toHaveTextContent('Everything on it is erased for good: ntfs "Backup" (4.0 TB)');
    const erase = within(dialog).getByRole('button', { name: 'Erase and add it' });
    expect(erase).toBeDisabled();
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: '1234' } });
    expect(erase).toBeDisabled();
    fireEvent.submit(erase);
    expect(api).not.toHaveBeenCalledWith('/api/disks/add', expect.anything());
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: '9xyz' } });
    expect(erase).toBeEnabled();
    fireEvent.click(erase);
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/disks/add', expect.anything()));
  });

  it('chooses nothing by itself when there are several, and says so when there are none', async () => {
    stubApi({ '/disks': drives(NEW, { ...OLD, path: '/dev/sde' }), '/jobs': JOBS });
    renderAt(<AddDrivePage />);
    expect(await screen.findByRole('button', { name: 'Add this drive' })).toBeDisabled();
  });

  it('says what to do when no unused drive is found', async () => {
    stubApi({ '/disks': drives(), '/jobs': JOBS });
    renderAt(<AddDrivePage />);
    expect(await screen.findByText('No unused drive was found.')).toBeInTheDocument();
  });

  it('suggests a job by what the drive is', () => {
    const data = drives(NEW);
    expect(suggestedUse(NEW, data)).toBe('pool');
    expect(suggestedUse({ ...NEW, kind: 'SSD' }, data)).toBe('fast');
    expect(suggestedUse(NEW, { ...data, targets: { fast: '/mnt/fast', pool: null } })).toBe('fast');
    expect(driveLine({ ...NEW, usb: true })).toBe('USB hard drive · 4 TB · serial ending 9XYZ · /dev/sdd');
  });
});

describe('FastDrivesCard', () => {
  it('moves a job to the drive and marks the one already there', async () => {
    const fast = [{ incomplete: true, model: 'Example SSD', mount: '/mnt/fast', transcodes: false }];
    const api = stubApi({ '/disks': { ...drives(), fast }, '/jobs': JOBS, 'POST /disks/fast': { job: JOB } });
    renderAt(<FastDrivesCard />);
    const list = await screen.findByRole('list', { name: 'Jobs for /mnt/fast' });
    expect(list).toHaveTextContent('Unfinished downloads (SABnzbd)');
    expect(within(list).getAllByRole('button')).toHaveLength(1);
    fireEvent.click(within(list).getByRole('button', { name: /Plex's transcodes/ }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('anything playing stops for a minute or two');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move it there' }));
    expect(await screen.findByText('job page')).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith(
      '/api/disks/fast',
      expect.objectContaining({ body: JSON.stringify({ job: 'transcodes', mount: '/mnt/fast' }) }),
    );
  });
});

describe('running a job again', () => {
  it('is only for sb jobs: anything else would start an install', () => {
    expect(['install', 'update', 'validate'].every((kind) => canRunAgain({ kind }))).toBe(true);
    expect(['disk', 'recyclarr', 'selfupdate'].some((kind) => canRunAgain({ kind }))).toBe(false);
  });
});
