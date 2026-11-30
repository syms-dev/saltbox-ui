import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FourK, FourKFilm, FourKFilms } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { FourKCard, copyState, fourkStep, syncSummary } from './fourk-card';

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

const READY: FourK = { ...CONNECTING, connect: { summary: { done: 2 }, tasks: [] } };

const TROY: FourKFilm = {
  copy: { has_file: true, ours: true, size: 58e9 },
  marked: true,
  title: 'Troy',
  tmdb_id: 2,
  year: 2004,
};
const DUNE: FourKFilm = { copy: null, marked: false, title: 'Dune', tmdb_id: 1, year: 2021 };

const FILMS: FourKFilms = { films: [TROY, DUNE], held: [], marked: 1, more: 0, profile: 'UHD Bluray + WEB' };

describe('copyState and syncSummary', () => {
  it('say where a copy stands and what a sync did', () => {
    expect(copyState(TROY)).toBe('in 4K · 54.0 GiB');
    expect(copyState(DUNE)).toBe('');
    expect(copyState({ ...TROY, copy: { has_file: false, ours: true, size: 0 } })).toBe('4K: searching');
    expect(copyState({ ...TROY, copy: { has_file: false, ours: false, size: 0 } })).toBe(
      '4K: wanted (added another way)',
    );
    expect(syncSummary({ added: ['Dune'], errors: [], held: [], removed: [] })).toBe('added Dune.');
    expect(syncSummary({ added: [], errors: [], held: [], removed: [] })).toBe('Nothing to change.');
  });
});

describe('choosing films', () => {
  it('adds a 4K copy at once, and removes one only after asking', async () => {
    const api = stubApi({
      '/fourk': READY,
      '/fourk/films': FILMS,
      'POST /fourk/mark': { added: [], errors: [], held: [], removed: [] },
    });
    renderAt(<FourKCard />);
    const list = await screen.findByRole('list', { name: 'Films' });
    expect(screen.getByText(/profile UHD Bluray \+ WEB/)).toBeInTheDocument();
    expect(screen.queryByText(/For the TRaSH Guides 4K profile/)).toBeNull();
    expect(list).toHaveTextContent('in 4K · 54.0 GiB');
    fireEvent.click(within(list).getByRole('button', { name: 'Add 4K' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/fourk/mark',
        expect.objectContaining({ body: JSON.stringify({ marked: true, tmdb_id: 1 }) }),
      ),
    );
    fireEvent.click(within(list).getByRole('button', { name: 'Remove 4K' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove the 4K copy of Troy?' });
    expect(dialog).toHaveTextContent('and its files (54.0 GiB)');
    expect(dialog).toHaveTextContent('The 1080p copy stays.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove 4K' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/fourk/mark',
        expect.objectContaining({ body: JSON.stringify({ marked: false, tmdb_id: 2 }) }),
      ),
    );
  });

  it('asks before removing copies a scheduled sync held back', async () => {
    const api = stubApi({
      '/fourk': READY,
      '/fourk/films': { ...FILMS, held: [1, 2, 3, 4] },
      'POST /fourk/sync': { added: [], errors: [], held: [], removed: ['a', 'b', 'c', 'd'] },
    });
    renderAt(<FourKCard />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove them' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove 4 4K copies?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove them' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/fourk/sync',
        expect.objectContaining({ body: JSON.stringify({ confirmed: true }) }),
      ),
    );
  });
});

describe('the 4K profile', () => {
  it('points at Quality profiles while Radarr 4K has only its own', async () => {
    stubApi({ '/fourk': READY, '/fourk/films': { ...FILMS, profile: 'Ultra-HD' } });
    renderAt(<FourKCard />);
    expect(await screen.findByText(/For the TRaSH Guides 4K profile/)).toBeInTheDocument();
  });
});
