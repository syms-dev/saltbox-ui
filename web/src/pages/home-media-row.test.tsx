import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { MediaSnapshot } from '../api/types';
import { renderAt, stubApi } from '../test-utils';
import { MediaRow } from './home-media';

const withUpcoming = (upcoming: NonNullable<MediaSnapshot['upcoming']>): MediaSnapshot => ({
  checked_at: 1,
  upcoming,
});

describe('Coming up', () => {
  it('says which calendar could not be read instead of claiming nothing is on', async () => {
    stubApi({});
    renderAt(
      <MediaRow
        media={withUpcoming({
          available: true,
          errors: ['sonarr: Bad Request - Invalid Hostname'],
          items: [],
        })}
      />,
    );
    expect(await screen.findByText('Could not read sonarr: Bad Request - Invalid Hostname')).toBeInTheDocument();
    expect(screen.queryByText(/Nothing monitored/)).not.toBeInTheDocument();
  });

  it('still says when there is genuinely nothing this week', async () => {
    stubApi({});
    renderAt(
      <MediaRow
        media={{
          ...withUpcoming({ available: true, errors: [], items: [] }),
          plex: { available: true, sessions: [] } as unknown as NonNullable<MediaSnapshot['plex']>,
        }}
      />,
    );
    expect(await screen.findByText('Nothing monitored airs or releases this week.')).toBeInTheDocument();
  });
});

describe('Now playing', () => {
  it('says where a stream is converted, and why', async () => {
    stubApi({});
    renderAt(
      <MediaRow
        media={{
          checked_at: 1,
          plex: {
            available: true,
            sessions: [
              {
                advice: 'Turn subtitles off, or choose a text (SRT) subtitle.',
                hw: 'cpu',
                player: 'Frame TV',
                progress: 10,
                reason: 'Subtitles are burned into the picture',
                state: 'playing',
                subtitle: '2004',
                title: 'Troy',
                transcoding: true,
                type: 'movie',
                user: 'brother',
              },
            ],
          } as unknown as NonNullable<MediaSnapshot['plex']>,
        }}
      />,
    );
    expect(await screen.findByText(/brother on Frame TV · converting on the CPU/)).toBeInTheDocument();
    expect(screen.getByText('Subtitles are burned into the picture')).toBeInTheDocument();
    expect(screen.getByText('Turn subtitles off, or choose a text (SRT) subtitle.')).toBeInTheDocument();
  });
});

describe('freshness', () => {
  const media = withUpcoming({ available: true, errors: ['sonarr: timed out'], items: [] });

  it('says nothing while the snapshot is fresh', async () => {
    stubApi({});
    renderAt(<MediaRow media={media} />);
    expect(await screen.findByText('Could not read sonarr: timed out')).toBeInTheDocument();
    expect(screen.queryByText(/not updated since/)).not.toBeInTheDocument();
  });

  it('says when it stopped refreshing, so old speeds are not read as live', async () => {
    stubApi({});
    renderAt(<MediaRow media={media} stale="Media: not updated since 3 minutes ago: is the server reachable?" />);
    const note = await screen.findByText(/^Media: not updated since 3 minutes ago/);
    expect(note).toHaveAttribute('role', 'status');
  });
});
