import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Disk, Overview } from '../api/types';
import { Loading } from '../components/query-state';
import { renderAt, respond } from '../test-utils';
import { useOverview } from '../api/queries';
import { attentionItems } from './home-attention';
import { StoragePage } from './server-pages';

const GB = 1024 ** 3;
const disk = (path: string, extra: Partial<Disk> = {}): Disk => ({
  free: 60 * GB,
  path,
  percent: 40,
  total: 100 * GB,
  used: 40 * GB,
  ...extra,
});

const overview = (disks: Disk[]): Overview => ({
  config_issues: {},
  containers: { available: true, running: 1, stopped: [], total: 1, unhealthy: [] },
  host: { disks, mounts: [], reboot_required: false, units: [] },
  install: { configs_present: true, installed: true, roles_with_facts: [] },
  jobs: { busy: false, current: null, lock: null, recent: [] },
  services: [],
  updates: { checked_at: null, pending: [], running: false },
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a drive that stopped answering', () => {
  it('is a problem on Home, once, whatever its old figures say', () => {
    const items = attentionItems(overview([disk('/'), disk('/mnt/remote', { percent: 97, stalled: true })]));
    expect(items.map((item) => item.title)).toEqual(['/mnt/remote is not answering']);
    expect(items[0]?.tone).toBe('danger');
  });

  it('is named on Storage, without a meter that looks current', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => respond(overview([disk('/'), disk('/mnt/remote', { stalled: true })]))),
    );
    renderAt(<StoragePage />);
    expect(await screen.findByText('Not answering')).toBeInTheDocument();
    expect(screen.getByText(/Before that, 60.0 GiB of 100.0 GiB were free/)).toBeInTheDocument();
    expect(screen.getAllByText('40% used')).toHaveLength(1);
  });
});

describe('a refresh that fails', () => {
  function Again(): React.ReactNode {
    const query = useOverview();
    return (
      <>
        <button onClick={() => void query.refetch()} type="button">
          again
        </button>
        <span>{query.isRefetchError ? 'failed' : 'fine'}</span>
      </>
    );
  }

  it('leaves the page up with what it last knew', async () => {
    let ok = true;
    vi.stubGlobal(
      'fetch',
      vi.fn(() => (ok ? respond(overview([disk('/')])) : respond({ detail: 'busy' }, 503))),
    );
    renderAt(
      <>
        <Again />
        <StoragePage />
      </>,
    );
    expect(await screen.findByText('40% used')).toBeInTheDocument();
    ok = false;
    fireEvent.click(screen.getByRole('button', { name: 'again' }));
    expect(await screen.findByText('failed')).toBeInTheDocument();
    expect(screen.getByText('40% used')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('Loading', () => {
  it('says so when it takes longer than usual', () => {
    vi.useFakeTimers();
    renderAt(<Loading what="your server" />);
    expect(screen.getByText(/Loading/).parentElement).toHaveTextContent(/^Loading your server…$/);
    act(() => void vi.advanceTimersByTime(9_000));
    expect(screen.getByText(/Loading/).parentElement).toHaveTextContent('taking longer than usual');
  });
});
