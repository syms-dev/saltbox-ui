import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FourK } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { FourKCard, fourkStep } from './fourk-card';

const NONE: FourK = {
  connect: null,
  folder: '/mnt/unionfs/Media/Movies-4K',
  installed: false,
  instance: 'radarr4k',
  listed: false,
  radarr: true,
  running: false,
};

const CONNECTING: FourK = {
  ...NONE,
  connect: {
    summary: { done: 1, todo: 1 },
    tasks: [
      {
        app: 'Radarr',
        detail: 'will add /mnt/unionfs/Media/Movies-4K',
        id: 'radarr4k:rootfolder',
        status: 'todo',
        title: 'Root folder',
      },
      { app: 'Prowlarr', detail: '', id: 'prowlarr:radarr4k', status: 'done', title: 'Sync to Radarr4k' },
    ],
  },
  installed: true,
  listed: true,
  running: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('fourkStep', () => {
  it('names the one step to take next', () => {
    expect(fourkStep({ ...NONE, radarr: false })).toBe('radarr');
    expect(fourkStep(NONE)).toBe('install');
    expect(fourkStep({ ...NONE, installed: true, listed: true })).toBe('starting');
    expect(fourkStep(CONNECTING)).toBe('connect');
    expect(fourkStep({ ...CONNECTING, connect: { summary: { done: 2 }, tasks: [] } })).toBe('ready');
  });
});

describe('FourKCard', () => {
  it('sets up the 4K Radarr only after saying what it changes', async () => {
    const api = stubApi({
      '/fourk': NONE,
      '/jobs': { busy: false, current: null, jobs: [], lock: null },
      'POST /fourk/setup': { id: 'job7', kind: 'install', status: 'running', tags: ['radarr'] },
    });
    renderAt(<FourKCard />);
    const card = await screen.findByRole('region', { name: '4K copies' });
    await within(card).findByText(/A second Radarr for 4K/);
    fireEvent.click(within(card).getByRole('button', { name: 'Set up Radarr 4K' }));
    const dialog = await screen.findByRole('dialog', { name: 'Set up a 4K Radarr?' });
    expect(dialog).toHaveTextContent('Adds radarr4k to radarr_instances');
    expect(dialog).toHaveTextContent('Nothing is downloaded yet');
    expect(api).not.toHaveBeenCalledWith('/api/fourk/setup', expect.anything());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Set up Radarr 4K' }));
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/fourk/setup', expect.anything()));
  });

  it('lists the 4K Radarr’s connections and connects what is left', async () => {
    const api = stubApi({
      '/fourk': CONNECTING,
      'POST /fourk/connect': { summary: { done: 2 }, tasks: [] },
    });
    renderAt(<FourKCard />);
    const list = await screen.findByRole('list', { name: 'Radarr 4K connections' });
    expect(list).toHaveTextContent('Radarr: Root folder');
    expect(list).toHaveTextContent('will add /mnt/unionfs/Media/Movies-4K');
    fireEvent.click(screen.getByRole('button', { name: 'Connect Radarr 4K' }));
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/fourk/connect', expect.anything()));
  });

  it('says to install Radarr first when there is none', async () => {
    stubApi({ '/fourk': { ...NONE, radarr: false } });
    renderAt(<FourKCard />);
    expect(await screen.findByText(/Install Radarr first/)).toBeInTheDocument();
  });
});
