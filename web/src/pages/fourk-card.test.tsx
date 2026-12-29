import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FourK, FourKFilm, FourKFilms } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { FourKCard, Moving, copyState, fourkStep, setupSteps, syncSummary, timeLeft } from './fourk-card';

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
    await within(card).findByText('Step 1 of 3: Set up Radarr 4K');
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

const NONE_FOUND = { failed: [], films: [], moving: 0 };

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
      '/fourk/found': NONE_FOUND,
      'POST /fourk/mark': { added: [], errors: [], held: [], removed: [] },
    });
    renderAt(<FourKCard />);
    const list = await screen.findByRole('list', { name: 'Films' });
    expect(screen.getByText(/profile UHD Bluray \+ WEB/)).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Setting up 4K copies' })).toBeNull(); // all three done
    expect(screen.getByText('Radarr 4K is ready.')).toBeInTheDocument();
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
      '/fourk/found': NONE_FOUND,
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
    stubApi({ '/fourk': READY, '/fourk/films': { ...FILMS, profile: 'Ultra-HD' }, '/fourk/found': NONE_FOUND });
    renderAt(<FourKCard />);
    expect(await screen.findByText('Step 3 of 3: Give it the 4K profile')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Set the 4K profile' })).toHaveAttribute('href', '/library/profiles');
  });
});

describe('4K films already in Movies', () => {
  const FOUND = {
    failed: [],
    films: [
      {
        blocked: '',
        profile_to: 'HD Bluray + WEB',
        quality: 'Bluray-2160p',
        size: 60e9,
        title: 'Dune',
        tmdb_id: 1,
        year: 2021,
      },
      { blocked: '', profile_to: '', quality: 'WEBDL-2160p', size: 20e9, title: 'Troy', tmdb_id: 2, year: 2004 },
      {
        blocked: "its profile 'Any' accepts 4K, and your Radarr has no 1080p profile to move it to",
        profile_to: '',
        quality: 'Bluray-2160p',
        size: 50e9,
        title: 'Arrival',
        tmdb_id: 4,
        year: 2016,
      },
    ],
    moving: 0,
  };

  it('moves the ones it can, after saying what happens, and says why the rest wait', async () => {
    const api = stubApi({
      '/fourk': READY,
      '/fourk/films': FILMS,
      '/fourk/found': FOUND,
      'POST /fourk/move': { skipped: [], started: ['Dune', 'Troy'] },
    });
    renderAt(<FourKCard />);
    const list = await screen.findByRole('list', { name: '4K films in Movies' });
    expect(list).toHaveTextContent("Not yet: its profile 'Any' accepts 4K");
    expect(within(list).getAllByRole('button', { name: 'Move' })[2]).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Move all 2' }));
    const dialog = await screen.findByRole('dialog', { name: 'Move 2 films to the 4K library?' });
    expect(dialog).toHaveTextContent('Nothing is deleted.');
    expect(dialog).toHaveTextContent('searches for a 1080p copy');
    expect(dialog).toHaveTextContent('first put on a 1080p one');
    expect(list).toHaveTextContent('Then put on HD Bluray + WEB, so it stays 1080p.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move to 4K' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/fourk/move',
        expect.objectContaining({ body: JSON.stringify({ tmdb_ids: [1, 2] }) }),
      ),
    );
  });

  it('shows moves under way and failures', async () => {
    stubApi({
      '/fourk': READY,
      '/fourk/films': FILMS,
      '/fourk/found': {
        failed: ["Troy: Radarr 4K's import failed; nothing was moved"],
        films: [],
        moving: 1,
        progress: { bytes_per_second: null, current: null, done: 0, seconds_left: null, total: 1, waiting: 1 },
      },
    });
    renderAt(<FourKCard />);
    expect(await screen.findByText('Moving to 4K: 0 of 1 done')).toBeInTheDocument();
    expect(screen.getByText(/import failed; nothing was moved/)).toBeInTheDocument();
  });
});

describe('setupSteps', () => {
  it('ticks off each step as it is done', () => {
    const done = (data: FourK, profile: string | null): boolean[] =>
      setupSteps(data, fourkStep(data), profile).map((step) => step.done);
    expect(done(NONE, null)).toEqual([false, false, false]);
    expect(done(CONNECTING, null)).toEqual([true, false, false]);
    expect(done(READY, 'Ultra-HD')).toEqual([true, true, false]);
    expect(done(READY, 'UHD Bluray + WEB')).toEqual([true, true, true]);
  });
});

describe('moving progress', () => {
  it('says the time left the way people do', () => {
    expect(timeLeft(30)).toBe('under a minute');
    expect(timeLeft(12 * 60)).toBe('about 12 min');
    expect(timeLeft(80 * 60)).toBe('about 1 h 20 min');
    expect(timeLeft(120 * 60)).toBe('about 2 h');
  });

  it('shows done of total, the film moving now, and the time left', () => {
    render(
      <Moving
        at={1_100_000}
        progress={{
          bytes_per_second: 200e6,
          current: { size: 60e9, started: 1000, title: 'Dune' },
          done: 3,
          seconds_left: 80 * 60,
          total: 21,
          waiting: 17,
        }}
      />,
    );
    expect(screen.getByText('Moving to 4K: 3 of 21 done')).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: '3 of 21 films moved' })).toHaveAttribute('value', '3');
    expect(screen.getByText(/Now: Dune \(55\.9 GiB\), for 2 min/)).toBeInTheDocument();
    expect(
      screen.getByText(/17 waiting: Radarr 4K moves one film at a time\. About 1 h 20 min left, at 190\.7 MiB\/s/),
    ).toBeInTheDocument();
  });

  it('waits for the first film before estimating', () => {
    render(
      <Moving
        progress={{ bytes_per_second: null, current: null, done: 0, seconds_left: null, total: 21, waiting: 21 }}
      />,
    );
    expect(screen.getByText(/The time left shows once the first film has moved\./)).toBeInTheDocument();
  });
});
