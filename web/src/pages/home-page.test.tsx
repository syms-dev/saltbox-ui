import { fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderAt, stubApi } from '../test-utils';
import type { Attention } from './home-attention';
import { ProblemList, freshness, updatesLine } from './home-page';

afterEach(() => {
  vi.unstubAllGlobals();
});

const problem = (n: number, tone: Attention['tone'] = 'warn'): Attention => ({
  actions: [{ kind: 'link', label: 'How to fix', to: '/health' }],
  detail: `Problem ${n} detail. The long explanation is on Health.`,
  id: `p${n}`,
  title: `Problem ${n}`,
  tone,
});

describe('updatesLine', () => {
  it('is one atomic message with what the updates are', () => {
    expect(updatesLine(4, true, true)).toBe('6 updates available: 4 apps, Saltbox, Saltbox UI');
    expect(updatesLine(1, false, false)).toBe('1 update available: 1 app');
    expect(updatesLine(0, false, true)).toBe('1 update available: Saltbox UI');
    expect(updatesLine(0, false, false)).toBeNull();
  });
});

describe('freshness', () => {
  it('says when Home last heard from the server, and calls it out when that is too long ago', () => {
    const now = 1_000_000;
    expect(freshness(now - 5_000, now)).toEqual({ label: 'Updated just now', stale: false });
    const stale = freshness(now - 5 * 60_000, now);
    expect(stale.stale).toBe(true);
    expect(stale.label).toMatch(/^Not updated since .*: is the server reachable\?$/);
  });
});

describe('ProblemList', () => {
  it('shows a few, the top fix as the only filled button, and the rest on request', () => {
    stubApi({ '/jobs': { busy: false, current: null, jobs: [], lock: null } });
    renderAt(<ProblemList items={[problem(1, 'danger'), problem(2), problem(3), problem(4), problem(5)]} />);
    const list = screen.getByRole('list', { name: 'Problems' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(3);
    const fixes = within(list).getAllByRole('link', { name: 'How to fix' });
    expect(fixes[0]).toHaveClass('primary');
    expect(fixes.slice(1).some((link) => link.classList.contains('primary'))).toBe(false);
    // Detail kept to two lines when the rest is on the page the link opens.
    expect(within(list).getByText(/^Problem 1 detail\./)).toHaveClass(/clamp/);
    fireEvent.click(screen.getByRole('button', { name: 'Show 2 more' }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(5);
    expect(screen.getByRole('button', { name: 'Show fewer' })).toHaveAttribute('aria-expanded', 'true');
  });
});
