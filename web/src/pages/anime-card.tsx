import { Clapperboard, LoaderCircle, Search } from 'lucide-react';
import { useDeferredValue, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import {
  useAnime,
  useAnimeAuto,
  useAnimeShows,
  useConnectAnime,
  useJobs,
  useMoveAnime,
  useSetupAnime,
} from '../api/queries';
import type { Anime, AnimeShow } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { formatBytes } from '../format';
import { Connections, Moving, StepList } from './fourk-card';
import type { SetupStep } from './fourk-card';
import { BackToLibrary, CardTitle } from './library-back';
import styles from './recyclarr-card.module.css';

type Step = 'sonarr' | 'install' | 'starting' | 'connect' | 'ready';

/** How far the anime library is set up: the one step to take next. */
export function animeStep(data: Anime): Step {
  if (!data.sonarr) return 'sonarr';
  if (!data.listed || !data.installed) return 'install';
  if (!data.running || data.connect === null) return 'starting';
  const open = (data.connect.summary.todo ?? 0) + (data.connect.summary.error ?? 0);
  return open > 0 ? 'connect' : 'ready';
}

/** The three steps to an anime library, and which are done. The last two happen by themselves. */
export function animeSteps(data: Anime, step: Step, profile: string | null): SetupStep[] {
  return [
    {
      detail: `A second Sonarr, keeping its shows in ${data.folder}. It then connects itself. Your first Sonarr restarts while it installs.`,
      done: data.listed && data.installed,
      label: 'Set up Sonarr Anime',
    },
    {
      detail: data.connecting
        ? 'This happens by itself, a minute or two after it starts: its folder, download apps, indexers, Autoscan and Plex library.'
        : 'Its folder, download apps, indexers, Autoscan and Plex library, like the first Sonarr.',
      done: step === 'ready',
      label: 'Connect it',
    },
    {
      detail: data.recyclarr
        ? 'If you use Quality profiles here, the TRaSH Guides anime profile is added by itself. If not, save and sync them once.'
        : 'Install Recyclarr and save Quality profiles: Sonarr Anime then gets the TRaSH Guides anime profile.',
      done: (profile ?? '').toLowerCase().includes('anime'),
      label: 'Give it the anime profile',
    },
  ];
}

/** "Cowboy Bebop (1998) · 26 episodes · 21 GB", without the title. */
export function showLine(show: AnimeShow): string {
  const episodes = `${show.episodes} episode${show.episodes === 1 ? '' : 's'}`;
  return [show.year, show.episodes === 0 ? 'nothing downloaded' : `${episodes} · ${formatBytes(show.size)}`]
    .filter((part) => part !== null)
    .join(' · ');
}

/** Shows in the first Sonarr: anime, or whatever a search finds, each with a way to move it. */
function Shows({ data, primary }: { data: Anime; primary: boolean }): React.ReactNode {
  const [query, setQuery] = useState('');
  const deferred = useDeferredValue(query.trim());
  // How moves are going, and the anime found: the same answer the page itself reads.
  const all = useAnimeShows('', true);
  const found = useAnimeShows(deferred, true);
  const move = useMoveAnime();
  const auto = useAnimeAuto();
  const confirm = useConfirm();
  const toast = useToast();

  if (all.data === undefined) {
    return (
      <p className="muted small">
        {all.isError ? `Could not read Sonarr: ${all.error.message}` : 'Reading your shows…'}
      </p>
    );
  }
  const { failed, progress, waiting } = all.data;
  const searching = deferred !== '';
  const listed = found.data ?? all.data;
  const ready = all.data.shows.filter((show) => show.blocked === '');

  async function moveThem(shows: AnimeShow[]): Promise<void> {
    const one = shows.length === 1;
    const total = shows.reduce((sum, show) => sum + show.size, 0);
    const ok = await confirm({
      body: (
        <>
          <p>
            Sonarr moves {one ? 'the folder' : 'their folders'} ({formatBytes(total)}) from TV into{' '}
            <code>{data.folder}</code>. Sonarr Anime takes {one ? 'the show' : 'the shows'} over with the same seasons
            and episodes monitored, and only then your first Sonarr forgets {one ? 'it' : 'them'}. No file is deleted.
          </p>
          <p>
            In Plex {one ? 'it moves' : 'they move'} from TV Shows to Anime. Nothing is downloaded now; later, Sonarr
            Anime may replace an episode with a release its own profile prefers.
          </p>
          {data.bazarr ? (
            <p>
              Bazarr follows only your first Sonarr, so it stops fetching subtitles for {one ? 'this show' : 'them'}.
            </p>
          ) : null}
        </>
      ),
      confirmLabel: 'Move to Anime',
      title: one ? `Move ${shows[0]?.title ?? 'this show'} to Anime?` : `Move ${shows.length} shows to Anime?`,
    });
    if (!ok) return;
    move.mutate(
      shows.map((show) => show.tvdb_id),
      {
        onError: (error) => toast({ body: error.message, title: 'Nothing was moved', tone: 'danger' }),
        onSuccess: (result) =>
          toast({
            body: [
              result.started.length > 0 ? `Moving ${result.started.join(', ')}.` : '',
              ...result.skipped.map((skip) => `${skip.title}: ${skip.why}.`),
            ]
              .filter((line) => line !== '')
              .join(' '),
            title: result.started.length > 0 ? 'Moving to Anime' : 'Nothing was moved',
            tone: result.skipped.length > 0 ? 'danger' : 'ok',
          }),
      },
    );
  }

  async function setAuto(on: boolean): Promise<void> {
    const now = ready.filter((show) => show.certain).length;
    if (on && now > 0) {
      const ok = await confirm({
        body: (
          <p>
            {now} anime show{now === 1 ? ' is' : 's are'} in TV Shows now, and {now === 1 ? 'moves' : 'move'} within a
            minute or so. From then on, new anime moves once its downloads are in. No file is deleted.
          </p>
        ),
        confirmLabel: 'Turn on',
        title: 'Move anime by itself?',
      });
      if (!ok) return;
    }
    auto.mutate(on, {
      onError: (error) => toast({ body: error.message, title: 'Nothing was changed', tone: 'danger' }),
      onSuccess: () => toast({ title: on ? 'New anime moves by itself' : 'Anime stays until you move it', tone: 'ok' }),
    });
  }

  return (
    <>
      {progress === null ? null : <Moving app="Sonarr" noun="show" progress={progress} to="Anime" />}
      {[...failed, ...waiting].map((line) => (
        <p className="note warn small" key={line}>
          {line}
        </p>
      ))}
      <label className={styles['profile']}>
        <input
          checked={all.data.auto}
          disabled={auto.isPending}
          onChange={(event) => void setAuto(event.target.checked)}
          type="checkbox"
        />
        <span>
          <strong>Move new anime by itself</strong>
          <span className="muted small">
            Requests from Seerr always arrive in your first Sonarr. With this on, anime among them moves here once its
            downloads are in. Checked every 15 minutes.
          </span>
        </span>
      </label>
      <div className="stack-sm">
        <h2 className={styles['section']}>Anime in TV Shows</h2>
        <label className="row">
          <Search aria-hidden="true" size={16} />
          <span className="visually-hidden">Search all your shows</span>
          <input
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search all your shows"
            type="search"
            value={query}
          />
        </label>
        {listed.shows.length === 0 ? (
          <p className="muted small">
            {searching
              ? `No show in your first Sonarr matches “${deferred}”.`
              : 'None left: your first Sonarr has no show marked as anime. Add new anime in Sonarr Anime.'}
          </p>
        ) : (
          <ul aria-label={searching ? 'Shows found' : 'Anime in TV Shows'} className={styles['films']}>
            {listed.shows.map((show) => (
              <li key={show.tvdb_id}>
                <span className={styles['filmName']}>
                  <strong>{show.title}</strong> <span className="muted">{showLine(show)}</span>
                  {show.blocked !== '' ? (
                    <span className="small muted">Not yet: {show.blocked}.</span>
                  ) : (
                    <span className="small muted">
                      {show.why === '' ? 'Not marked as anime' : `Found by: ${show.why}`}
                    </span>
                  )}
                </span>
                <button
                  aria-label={`Move ${show.title} to Anime`}
                  className="small"
                  disabled={show.blocked !== '' || move.isPending}
                  onClick={() => void moveThem([show])}
                  type="button"
                >
                  Move
                </button>
              </li>
            ))}
          </ul>
        )}
        {listed.more > 0 ? <p className="muted small">and {listed.more} more: search to narrow it down.</p> : null}
        {!searching && ready.length > 1 ? (
          <div className="row">
            <span className="spacer" />
            <button
              className={primary ? 'primary' : ''}
              disabled={move.isPending}
              onClick={() => void moveThem(ready)}
              type="button"
            >
              Move all {ready.length}
            </button>
          </div>
        ) : null}
      </div>
    </>
  );
}

/** The anime library: a second Sonarr with its own folder and Plex library, and moving into it. */
export function AnimeCard({ page = false }: { page?: boolean } = {}): React.ReactNode {
  const anime = useAnime();
  const setup = useSetupAnime();
  const link = useConnectAnime();
  const jobs = useJobs();
  const confirm = useConfirm();
  const toast = useToast();
  const navigate = useNavigate();
  const busy = jobs.data?.busy ?? false;

  async function install(data: Anime): Promise<void> {
    const ok = await confirm({
      body: (
        <>
          <p>
            Adds <code>{data.instance}</code> to <code>sonarr_instances</code> in your Saltbox inventory and runs{' '}
            <code>sb install sonarr</code>. Saltbox installs the new Sonarr at{' '}
            <code>{data.instance}.&lt;your domain&gt;</code> and reinstalls the first one, which restarts.
          </p>
          <p>
            It is then connected by itself: folder, download apps, indexers, Autoscan, an Anime library in Plex, and its
            quality profile if you use Quality profiles here. No show is moved until you say so.
          </p>
        </>
      ),
      confirmLabel: 'Set up Sonarr Anime',
      title: 'Set up a Sonarr for anime?',
    });
    if (!ok) return;
    setup.mutate(undefined, {
      onError: (error) => toast({ body: error.message, title: 'Could not start the job', tone: 'danger' }),
      onSuccess: (job) => {
        toast({
          href: `/activity/${job.id}`,
          linkLabel: 'Watch the log',
          title: 'Installing Sonarr Anime',
          tone: 'info',
        });
        void navigate(`/activity/${job.id}`);
      },
    });
  }

  function connectIt(): void {
    link.mutate(undefined, {
      onError: (error) => toast({ body: error.message, title: 'Connecting stopped', tone: 'danger' }),
      onSuccess: (result) =>
        toast({
          body: `${result.summary.done ?? 0} done, ${result.summary.error ?? 0} with problems`,
          title: 'Sonarr Anime connected',
          tone: (result.summary.error ?? 0) > 0 ? 'danger' : 'ok',
        }),
    });
  }

  const data = anime.data;
  const step = data === undefined ? null : animeStep(data);
  const ready = step === 'ready';
  const shows = useAnimeShows('', ready);
  const steps = data === undefined || step === null ? [] : animeSteps(data, step, shows.data?.profile ?? null);
  // The profile is known only once its shows are read: until then, no step to show.
  const current = ready && shows.data === undefined ? -1 : steps.findIndex((s) => !s.done);
  return (
    <>
      {page ? <BackToLibrary /> : null}
      <section aria-labelledby="anime-title" className="card stack-sm">
        <CardTitle className={styles['title']} id="anime-title" page={page}>
          <Clapperboard aria-hidden="true" size={18} /> Anime
        </CardTitle>
        <p className="muted small">
          Anime series in a library of their own, with releases picked for anime. Anime films stay in Movies.
        </p>
        <details className="small">
          <summary>How it works</summary>
          <ul className={styles['how']}>
            <li>Anime gets its own Sonarr (Sonarr Anime), folder and Plex library, beside TV Shows.</li>
            <li>Add new anime in Sonarr Anime. It looks for the releases the TRaSH Guides recommend for anime.</li>
            <li>
              Anime already in TV Shows can be moved. Your first Sonarr keeps a show until Sonarr Anime has every
              episode of it.
            </li>
            <li>
              A show counts as anime by its genre or series type in Sonarr, or as Japanese animation. You can move any
              other show too.
            </li>
          </ul>
        </details>
        {data === undefined ? (
          <p className="muted small">
            {anime.isError ? `Could not read it: ${anime.error.message}` : 'Reading your Sonarr setup…'}
          </p>
        ) : step === 'sonarr' ? (
          <p className="small">Install Sonarr first: anime gets a second Sonarr beside it.</p>
        ) : (
          <>
            {current === -1 ? (
              <p className="small">
                <strong>Sonarr Anime is ready.</strong> Its shows are kept in <code>{data.folder}</code>.
              </p>
            ) : (
              <div className={styles['setup']}>
                <StepList current={current} label="Setting up the anime library" steps={steps} />
                {step === 'install' ? (
                  <button
                    className="primary"
                    disabled={busy || setup.isPending}
                    onClick={() => void install(data)}
                    type="button"
                  >
                    Set up Sonarr Anime
                  </button>
                ) : step === 'connect' ? (
                  <button className="primary" disabled={link.isPending} onClick={connectIt} type="button">
                    {link.isPending ? <LoaderCircle aria-hidden="true" className="spin" size={16} /> : null}
                    {link.isPending ? 'Connecting…' : data.connecting ? 'Connect it now' : 'Connect Sonarr Anime'}
                  </button>
                ) : step === 'ready' ? (
                  <Link className="button primary" to="/library/profiles">
                    Open Quality profiles
                  </Link>
                ) : null}
              </div>
            )}
            {data.connect === null ? null : (
              <details className="small" open={step === 'connect' && !data.connecting}>
                <summary>Sonarr Anime&apos;s connections</summary>
                <Connections app="Sonarr Anime" tasks={data.connect.tasks} />
              </details>
            )}
            {ready ? <Shows data={data} primary={current === -1} /> : null}
          </>
        )}
      </section>
    </>
  );
}
