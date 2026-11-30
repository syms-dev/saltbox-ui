import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Doctor, DoctorFinding, PlexSession } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { DoctorCard, doctorAttention } from './doctor-card';
import { converting } from './home-media';

const PLEX: DoctorFinding = {
  check: 'plex-address',
  detail: 'Devices at home try the old address.',
  dismissed: false,
  evidence: ['ADVERTISE_IP=http://192.168.1.50:32400', 'enp2s0: 192.168.1.34'],
  fix: {
    confirm: 'Sets plex_role_lan_ip: 192.168.1.34.',
    id: 'plex-advertise',
    job: true,
    label: 'Advertise 192.168.1.34',
  },
  key: 'plex-address:plex:192.168.1.50>192.168.1.34',
  severity: 'warn',
  title: 'Plex advertises 192.168.1.50, but this server is now 192.168.1.34',
};

const SLOW: DoctorFinding = {
  check: 'link-speed',
  detail: 'That is usually the cable.',
  dismissed: true,
  evidence: [],
  fix: null,
  key: 'link-speed:enp2s0:100<2500',
  severity: 'warn',
  title: 'The network is running at 100 Mb/s',
};

function doctor(findings: DoctorFinding[], errors: string[] = []): Doctor {
  return {
    checked_at: Date.now() / 1000,
    checks: [
      { id: 'plex-address', title: "Plex's local address" },
      { id: 'link-speed', title: 'Network link speed' },
    ],
    errors,
    findings,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('doctorAttention', () => {
  it('puts each finding not dismissed on Home, with the way to its fix', () => {
    const items = doctorAttention(doctor([PLEX, SLOW]));
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ id: `doctor:${PLEX.key}`, title: PLEX.title, tone: 'warn' });
    expect(items[0]?.actions[0]).toMatchObject({ label: 'See the fix', to: '/health#doctor' });
    expect(doctorAttention(undefined)).toEqual([]);
  });
});

describe('converting', () => {
  const session = { transcoding: true } as PlexSession;
  it('says where Plex converts a stream', () => {
    expect(converting({ ...session, hw: 'gpu' })).toBe(' · converting on the GPU');
    expect(converting({ ...session, hw: 'cpu' })).toBe(' · converting on the CPU');
    expect(converting(session)).toBe(' · converting');
    expect(converting({ ...session, hw: '', transcoding: false })).toBe('');
  });
});

describe('DoctorCard', () => {
  it('says when nothing is found', async () => {
    stubApi({ '/doctor': () => doctor([]) });
    renderAt(<DoctorCard />);
    const card = await screen.findByRole('region', { name: 'Doctor' });
    await waitFor(() => expect(card).toHaveTextContent('Nothing found by 2 checks'));
  });

  it('shows a finding with its evidence, and fixes it only after asking', async () => {
    const api = stubApi({
      '/doctor': () => doctor([PLEX, SLOW], ['Network link speed: ethtool said nothing']),
      'POST /doctor/fix': () => ({ changed: [], fixed: 'plex-advertise', job: null }),
    });
    renderAt(<DoctorCard />);
    const card = await screen.findByRole('region', { name: 'Doctor' });
    const finding = await within(card).findByRole('article', { name: PLEX.title });
    expect(finding).toHaveTextContent('ADVERTISE_IP=http://192.168.1.50:32400');
    expect(card).toHaveTextContent('1 problem found by 2 checks');
    expect(card).toHaveTextContent('A check could not run: Network link speed: ethtool said nothing');
    expect(card).toHaveTextContent('1 dismissed finding');
    fireEvent.click(within(finding).getByRole('button', { name: 'Advertise 192.168.1.34' }));
    const dialog = await screen.findByRole('dialog', { name: 'Advertise 192.168.1.34?' });
    expect(dialog).toHaveTextContent('Sets plex_role_lan_ip: 192.168.1.34.');
    expect(api).not.toHaveBeenCalledWith('/api/doctor/fix', expect.anything());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Advertise 192.168.1.34' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/doctor/fix',
        expect.objectContaining({ body: JSON.stringify({ key: PLEX.key }) }),
      ),
    );
  });

  it('dismisses a finding by its key', async () => {
    const api = stubApi({ '/doctor': () => doctor([PLEX]), 'POST /dismissals': () => ({ dismissed: true }) });
    renderAt(<DoctorCard />);
    const finding = await screen.findByRole('article', { name: PLEX.title });
    fireEvent.click(within(finding).getByRole('button', { name: 'Dismiss' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        '/api/dismissals',
        expect.objectContaining({ body: JSON.stringify({ key: PLEX.key, kind: 'dismissed', label: PLEX.title }) }),
      ),
    );
  });
});
