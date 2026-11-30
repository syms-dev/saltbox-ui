import { screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FourK, RecyclarrStatus, SeedingStatus } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { LibraryPage, discStatus, fourkStatus, profilesStatus, seedingStatus } from './library-page';

const FOURK: FourK = {
  connect: { summary: { done: 3 }, tasks: [] },
  folder: '/mnt/unionfs/Media/Movies-4K',
  installed: true,
  instance: 'radarr4k',
  listed: true,
  radarr: true,
  running: true,
};

const RECYCLARR = {
  config_exists: true,
  installed: true,
  instances: { radarr: ['radarr'], sonarr: ['sonarr'] },
  last_job: null,
  managed: true,
  missing: { radarr: [], sonarr: [] },
  profiles: { radarr: [], sonarr: [] },
  running: true,
  selected: { radarr: ['a'], sonarr: ['b'] },
} as RecyclarrStatus;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('section status lines', () => {
  it('4K copies: what to do next, or how many films are in 4K', () => {
    expect(fourkStatus(undefined, undefined, undefined).label).toBe('Reading…');
    expect(fourkStatus({ ...FOURK, installed: false, listed: false }, undefined, undefined).label).toBe('Not set up');
    expect(fourkStatus({ ...FOURK, connect: { summary: { todo: 2 }, tasks: [] } }, undefined, undefined)).toEqual({
      label: 'Set up: connect Radarr 4K',
      tone: 'warn',
    });
    const found = {
      failed: [],
      films: [
        { blocked: '', profile_to: '', quality: 'Bluray-2160p', size: 1, title: 'Dune', tmdb_id: 1, year: 2021 },
        { blocked: 'no', profile_to: '', quality: 'Bluray-2160p', size: 1, title: 'X', tmdb_id: 2, year: 2020 },
      ],
      moving: 0,
    };
    expect(fourkStatus(FOURK, found, undefined).label).toBe('1 4K film to move out of Movies');
    const films = { films: [], held: [], marked: 3, more: 0, profile: null };
    expect(fourkStatus(FOURK, { ...found, films: [] }, films)).toEqual({ label: '3 films in 4K', tone: 'ok' });
  });

  it('quality profiles: saved, missing an instance, or not set up', () => {
    expect(profilesStatus({ ...RECYCLARR, installed: false }).label).toBe('Recyclarr is not installed');
    expect(profilesStatus({ ...RECYCLARR, config_exists: false }).tone).toBe('warn');
    expect(profilesStatus({ ...RECYCLARR, missing: { radarr: ['radarr4k'], sonarr: [] } }).label).toBe(
      'radarr4k not included yet',
    );
    expect(profilesStatus(RECYCLARR)).toEqual({ label: '2 profiles saved', tone: 'ok' });
  });

  it('seeding and disc images', () => {
    const seeding = { error: '', installed: true, seeding: { count: 3, size: 1 }, tools: [] } as SeedingStatus;
    expect(seedingStatus({ ...seeding, unlimited: true })).toEqual({
      label: 'No limit set; 3 still seeding',
      tone: 'warn',
    });
    expect(seedingStatus(seeding).label).toBe('3 still seeding');
    expect(discStatus({ instances: [{ blocked_by_profile: [], films: [], name: 'radarr', size: 0 }] }).label).toBe(
      'None found',
    );
    expect(discStatus({ instances: [{ error: 'down', name: 'radarr' }] }).label).toBe('Could not read Radarr');
  });
});

describe('LibraryPage', () => {
  it('lists each job as a link to its own page', async () => {
    stubApi({
      '/discimages': { instances: [] },
      '/fourk': { ...FOURK, installed: false, listed: false },
      '/recyclarr': RECYCLARR,
      '/seeding': { error: '', installed: false, tools: [] },
    });
    renderAt(<LibraryPage />);
    const list = await screen.findByRole('list', { name: 'Library' });
    expect(list).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /4K copies/ })).toHaveAttribute('href', '/library/4k');
    expect(screen.getByRole('link', { name: /Quality profiles/ })).toHaveAttribute('href', '/library/profiles');
    expect(screen.getByRole('link', { name: /Seeding/ })).toHaveAttribute('href', '/library/seeding');
    expect(screen.getByRole('link', { name: /Disc images/ })).toHaveAttribute('href', '/library/disc-images');
    expect(await screen.findByText('Not set up')).toBeInTheDocument();
  });
});
