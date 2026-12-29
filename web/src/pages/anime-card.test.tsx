import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Anime, AnimeShow, AnimeShows } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { AnimeCard, animeStep, animeSteps, showLine } from './anime-card';
import { animeStatus } from './library-page';

const NONE: Anime = {
  bazarr: true,
  connect: null,
  connecting: false,
  folder: '/mnt/unionfs/Media/Anime',
  installed: false,
  instance: 'sonarranime',
  listed: false,
  recyclarr: true,
  running: false,
  sonarr: true,
};
const OPEN = { summary: { done: 1, todo: 1 }, tasks: [] };
const READY: Anime = {
  ...NONE,
  connect: { summary: { done: 9 }, tasks: [] },
  installed: true,
  listed: true,
  running: true,
};

const BEBOP: AnimeShow = {
  blocked: '',
  certain: true,
  episodes: 26,
  size: 20 * 1024 ** 3,
  title: 'Cowboy Bebop',
  tvdb_id: 76885,
  why: 'genre Anime',
  year: 1998,
};
const FRIEREN: AnimeShow = { ...BEBOP, title: 'Frieren', tvdb_id: 424536, year: 2023 };
const SHOWS: AnimeShows = {
  auto: false,
  failed: [],
  in_anime: 0,
  more: 0,
  moving: 0,
  profile: '[Anime] Remux-1080p',
  progress: null,
  shows: [BEBOP, FRIEREN],
  waiting: [],
};
const JOBS = { busy: false, current: null, jobs: [], lock: null };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the steps', () => {
  it('names the one to take next', () => {
    expect(animeStep({ ...NONE, sonarr: false })).toBe('sonarr');
    expect(animeStep(NONE)).toBe('install');
    expect(animeStep({ ...NONE, installed: true, listed: true })).toBe('starting');
    expect(animeStep({ ...READY, connect: OPEN })).toBe('connect');
    expect(animeStep(READY)).toBe('ready');
    expect(animeSteps(READY, 'ready', 'Any').map((s) => s.done)).toEqual([true, true, false]);
    expect(animeSteps(READY, 'ready', '[Anime] Remux-1080p').every((s) => s.done)).toBe(true);
  });

  it('sums up the library in a line', () => {
    expect(animeStatus(undefined, undefined).label).toBe('Reading…');
    expect(animeStatus(NONE, undefined).label).toBe('Not set up');
    expect(animeStatus({ ...READY, connect: OPEN, connecting: true }, undefined).tone).toBe('muted');
    expect(animeStatus(READY, SHOWS)).toEqual({ label: '2 anime shows still in TV Shows', tone: 'warn' });
    expect(animeStatus(READY, { ...SHOWS, moving: 1 }).label).toBe('Moving 1 show');
    expect(animeStatus(READY, { ...SHOWS, failed: ['x'] }).label).toBe('1 show could not be moved');
    expect(animeStatus(READY, { ...SHOWS, in_anime: 2, shows: [] })).toEqual({ label: '2 shows in Anime', tone: 'ok' });
    expect(showLine({ ...BEBOP, episodes: 0 })).toBe('1998 · nothing downloaded');
  });
});

describe('AnimeCard', () => {
  it('sets up only after saying what it changes', async () => {
    const api = stubApi({
      '/anime': NONE,
      '/jobs': JOBS,
      'POST /anime/setup': { id: 'job7', kind: 'install', status: 'running', tags: ['sonarr'] },
    });
    renderAt(<AnimeCard page />);
    await screen.findByText('Step 1 of 3: Set up Sonarr Anime');
    fireEvent.click(screen.getByRole('button', { name: 'Set up Sonarr Anime' }));
    const dialog = await screen.findByRole('dialog', { name: 'Set up a Sonarr for anime?' });
    expect(dialog).toHaveTextContent('Adds sonarranime to sonarr_instances');
    expect(dialog).toHaveTextContent('No show is moved until you say so');
    expect(api).not.toHaveBeenCalledWith('/api/anime/setup', expect.anything());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Set up Sonarr Anime' }));
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/anime/setup', expect.anything()));
  });

  it('moves shows after saying what happens to them', async () => {
    const api = stubApi({
      '/anime': READY,
      '/anime/shows': SHOWS,
      '/jobs': JOBS,
      'POST /anime/move': { skipped: [], started: ['Cowboy Bebop', 'Frieren'] },
    });
    renderAt(<AnimeCard page />);
    const list = await screen.findByRole('list', { name: 'Anime in TV Shows' });
    expect(list).toHaveTextContent('Cowboy Bebop');
    expect(list).toHaveTextContent('Found by: genre Anime');
    fireEvent.click(screen.getByRole('button', { name: 'Move all 2' }));
    const dialog = await screen.findByRole('dialog', { name: 'Move 2 shows to Anime?' });
    expect(dialog).toHaveTextContent('No file is deleted');
    expect(dialog).toHaveTextContent('Bazarr follows only your first Sonarr');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move to Anime' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/anime/move',
        expect.objectContaining({ body: JSON.stringify({ tvdb_ids: [76885, 424536] }) }),
      ),
    );
  });

  it('shows how moves are going and what one is waiting for', async () => {
    const progress = {
      bytes_per_second: 200 * 1024 ** 2,
      current: { size: BEBOP.size, started: null, title: 'Cowboy Bebop' },
      done: 1,
      seconds_left: 1200,
      total: 3,
      waiting: 1,
    };
    stubApi({
      '/anime': READY,
      '/anime/shows': { ...SHOWS, moving: 2, progress, shows: [], waiting: ['Frieren: waiting for a download'] },
      '/jobs': JOBS,
    });
    renderAt(<AnimeCard page />);
    const moving = await screen.findByRole('group', { name: 'Moving to Anime' });
    expect(moving).toHaveTextContent('Moving to Anime: 1 of 3 done');
    expect(moving).toHaveTextContent('Sonarr moves one show at a time');
    expect(moving).toHaveTextContent('About 20 min left');
    expect(screen.getByText('Frieren: waiting for a download')).toBeInTheDocument();
  });

  it('asks before turning on moving by itself when that moves shows now', async () => {
    const api = stubApi({
      '/anime': READY,
      '/anime/shows': SHOWS,
      '/jobs': JOBS,
      'PUT /anime/auto': { auto: true },
    });
    renderAt(<AnimeCard page />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Move new anime by itself/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Move anime by itself?' });
    expect(dialog).toHaveTextContent('2 anime shows are in TV Shows now');
    expect(api).not.toHaveBeenCalledWith('/api/anime/auto', expect.anything());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on' }));
    await waitFor(() => expect(api).toHaveBeenCalledWith('/api/anime/auto', expect.anything()));
  });
});
