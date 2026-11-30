import { LoaderCircle, MonitorPlay, Search } from 'lucide-react';
import { useDeferredValue, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import {
  useConnectFourK,
  useFourK,
  useFourKFilms,
  useFourKFound,
  useJobs,
  useMarkFourK,
  useMoveFourK,
  useSetupFourK,
  useSyncFourK,
} from '../api/queries';
import type { FoundFilm, FourK, FourKFilm, FourKSyncResult, SetupTask } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { formatBytes } from '../format';
import { ICONS, LABELS } from './connect-page';
import connect from './connect-page.module.css';
import styles from './recyclarr-card.module.css';

type Step = 'radarr' | 'install' | 'starting' | 'connect' | 'ready';

/** How far the 4K library is set up: the one step to take next. */
export function fourkStep(data: FourK): Step {
  if (!data.radarr) return 'radarr';
  if (!data.listed || !data.installed) return 'install';
  if (!data.running || data.connect === null) return 'starting';
  const open = (data.connect.summary.todo ?? 0) + (data.connect.summary.error ?? 0);
  return open > 0 ? 'connect' : 'ready';
}

/** Recyclarr's 2160p profiles for Radarr (see the Quality profiles card). */
const TRASH_UHD = ['UHD Bluray + WEB', 'Remux + WEB 2160p'];

/** Where a film's 4K copy stands, in a few words. */
export function copyState(film: FourKFilm): string {
  if (film.copy === null) return film.marked ? '4K copy being added' : '';
  if (film.copy.has_file) return `in 4K · ${formatBytes(film.copy.size)}`;
  return film.copy.ours ? '4K: searching' : '4K: wanted (added another way)';
}

/** What a sync did, for a toast. */
export function syncSummary(result: FourKSyncResult): string {
  const parts = [
    result.added.length > 0 ? `added ${result.added.join(', ')}` : '',
    result.removed.length > 0 ? `removed ${result.removed.join(', ')}` : '',
    ...result.errors,
  ].filter((part) => part !== '');
  return parts.length === 0 ? 'Nothing to change.' : `${parts.join('; ')}.`;
}

/** 4K files already in the 1080p library: move them to Radarr 4K, and get 1080p instead. */
function AlreadyInMovies({ folder }: { folder: string }): React.ReactNode {
  const found = useFourKFound();
  const move = useMoveFourK();
  const confirm = useConfirm();
  const toast = useToast();
  const data = found.data;
  if (data === undefined) return null;
  const ready = data.films.filter((film) => film.blocked === '');
  if (data.films.length === 0 && data.moving === 0 && data.failed.length === 0) return null;

  async function moveThem(films: FoundFilm[]): Promise<void> {
    const total = films.reduce((sum, film) => sum + film.size, 0);
    const ok = await confirm({
      body: (
        <>
          <p>
            Radarr 4K takes over {films.length === 1 ? 'this film' : `these ${films.length} films`} and moves the 4K
            file{films.length === 1 ? '' : 's'} ({formatBytes(total)}) from Movies into <code>{folder}</code>, so in
            Plex {films.length === 1 ? 'it moves' : 'they move'} to the Movies 4K library. Nothing is deleted.
          </p>
          <p>
            Once a file has moved, your Radarr searches for a 1080p copy, which everyone else can play without
            converting. That is {films.length} download{films.length === 1 ? '' : 's'}.
            {films.some((film) => film.profile_to !== '')
              ? ' Films on a profile that accepts 4K are first put on a 1080p one, so they stay 1080p.'
              : ''}
          </p>
        </>
      ),
      confirmLabel: 'Move to 4K',
      title: `Move ${films.length} film${films.length === 1 ? '' : 's'} to the 4K library?`,
    });
    if (!ok) return;
    move.mutate(
      films.map((film) => film.tmdb_id),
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
            title: result.started.length > 0 ? 'Moving to 4K' : 'Nothing was moved',
            tone: result.skipped.length > 0 ? 'danger' : 'ok',
          }),
      },
    );
  }

  return (
    <div className="stack-sm">
      <p className="small">
        <strong>4K films already in Movies.</strong> These films&apos; files are 4K but sit in the 1080p library, so
        Plex converts them for everyone watching remotely.
      </p>
      {data.moving === 0 ? null : (
        <p className="note small">
          {data.moving} film{data.moving === 1 ? ' is' : 's are'} moving. Each then gets a 1080p search in your Radarr.
        </p>
      )}
      {data.failed.map((line) => (
        <p className="note warn small" key={line}>
          {line}
        </p>
      ))}
      {data.films.length === 0 ? null : (
        <ul aria-label="4K films in Movies" className={styles['films']}>
          {data.films.map((film) => (
            <li key={film.tmdb_id}>
              <span className={styles['filmName']}>
                <strong>{film.title}</strong>{' '}
                <span className="muted">
                  {film.year ?? ''} · {film.quality} · {formatBytes(film.size)}
                </span>
                {film.blocked === '' ? null : <span className="small muted">Not yet: {film.blocked}.</span>}
                {film.blocked === '' && film.profile_to !== '' ? (
                  <span className="small muted">Then put on {film.profile_to}, so it stays 1080p.</span>
                ) : null}
              </span>
              <button
                className="small"
                disabled={film.blocked !== '' || move.isPending}
                onClick={() => void moveThem([film])}
                type="button"
              >
                Move
              </button>
            </li>
          ))}
        </ul>
      )}
      {ready.length > 1 ? (
        <div className="row">
          <span className="spacer" />
          <button
            className="primary small"
            disabled={move.isPending}
            onClick={() => void moveThem(ready)}
            type="button"
          >
            Move all {ready.length}
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** The library, searchable: mark a film for 4K, or take its 4K copy away. */
function Films(): React.ReactNode {
  const [query, setQuery] = useState('');
  const deferred = useDeferredValue(query.trim());
  const films = useFourKFilms(deferred, true);
  const mark = useMarkFourK();
  const sync = useSyncFourK();
  const confirm = useConfirm();
  const toast = useToast();

  function done(title: string): (result: FourKSyncResult) => void {
    return (result) => toast({ body: syncSummary(result), title, tone: result.errors.length > 0 ? 'danger' : 'ok' });
  }

  function failed(error: Error): void {
    toast({ body: error.message, title: 'Nothing was changed', tone: 'danger' });
  }

  async function toggle(film: FourKFilm): Promise<void> {
    if (film.marked && film.copy?.ours === true) {
      const ok = await confirm({
        body: (
          <p>
            Deletes the 4K copy{film.copy.has_file ? ` and its files (${formatBytes(film.copy.size)})` : ''} from Radarr
            4K. The 1080p copy stays.
          </p>
        ),
        confirmLabel: 'Remove 4K',
        title: `Remove the 4K copy of ${film.title}?`,
        tone: 'danger',
      });
      if (!ok) return;
    }
    mark.mutate(
      { marked: !film.marked, tmdbId: film.tmdb_id },
      { onError: failed, onSuccess: done(film.marked ? `${film.title}: 4K removed` : `${film.title}: 4K added`) },
    );
  }

  async function removeHeld(count: number): Promise<void> {
    const ok = await confirm({
      body: (
        <p>
          {count} films lost their 4K mark at once, so their copies were held back. This deletes those 4K copies and
          their files; the 1080p copies stay.
        </p>
      ),
      confirmLabel: 'Remove them',
      title: `Remove ${count} 4K copies?`,
      tone: 'danger',
    });
    if (ok) sync.mutate(true, { onError: failed, onSuccess: done('4K copies removed') });
  }

  const data = films.data;
  const held = data?.held.length ?? 0;
  return (
    <div className="stack-sm">
      <p className="small">
        <strong>Step 3.</strong> Choose the films you want in 4K. Each gets a copy in Radarr 4K
        {data?.profile == null ? '' : ` (profile ${data.profile})`}, which searches for it. You can also tag a film{' '}
        <code>4k</code> in Radarr; that is picked up within 15 minutes.
      </p>
      {data === undefined || data.profile === null || TRASH_UHD.includes(data.profile) ? null : (
        <p className="note small">
          New copies get Radarr 4K&apos;s own &quot;{data.profile}&quot; profile. For the TRaSH Guides 4K profile, save
          and sync Quality profiles above first: Radarr 4K gets the 2160p ones.
        </p>
      )}
      {held === 0 ? null : (
        <div className="note warn row">
          <span className="small">
            {held} films lost their 4K mark at once, so their 4K copies were kept until you confirm.
          </span>
          <span className="spacer" />
          <button
            className="small danger"
            disabled={sync.isPending}
            onClick={() => void removeHeld(held)}
            type="button"
          >
            Remove them
          </button>
        </div>
      )}
      <label className="row">
        <Search aria-hidden="true" size={16} />
        <span className="visually-hidden">Search your films</span>
        <input
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search your films"
          type="search"
          value={query}
        />
      </label>
      {data === undefined ? (
        <p className="muted small">
          {films.isError ? `Could not read Radarr: ${films.error.message}` : 'Reading your films…'}
        </p>
      ) : (
        <>
          {data.marked === null ? null : (
            <p className="muted small">
              {data.marked} film{data.marked === 1 ? '' : 's'} marked for 4K.
            </p>
          )}
          <ul aria-label="Films" className={styles['films']}>
            {data.films.map((film) => (
              <li key={film.tmdb_id}>
                <span className={styles['filmName']}>
                  <strong>{film.title}</strong> <span className="muted">{film.year ?? ''}</span>
                  {copyState(film) === '' ? null : <span className="small muted">{copyState(film)}</span>}
                </span>
                <button
                  aria-pressed={film.marked}
                  className={`small ${film.marked ? '' : 'primary'}`}
                  disabled={mark.isPending}
                  onClick={() => void toggle(film)}
                  type="button"
                >
                  {film.marked ? 'Remove 4K' : 'Add 4K'}
                </button>
              </li>
            ))}
          </ul>
          {data.more > 0 ? <p className="muted small">and {data.more} more: search to narrow it down.</p> : null}
        </>
      )}
    </div>
  );
}

/** The 4K Radarr's steps from Connect apps, each with where it stands. */
function Connections({ tasks }: { tasks: SetupTask[] }): React.ReactNode {
  return (
    <ul aria-label="Radarr 4K connections" className={connect['tasks']}>
      {tasks.map((task) => (
        <li className={connect[task.status]} key={task.id}>
          <span className={connect['icon']} title={LABELS[task.status]}>
            {ICONS[task.status]}
          </span>
          <span className={connect['task']}>
            <span className={connect['taskTitle']}>
              {task.app}: {task.title}
            </span>
            {task.detail === '' ? null : <span className={connect['detail']}>{task.detail}</span>}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** 4K copies, step by step. This step: a second Radarr for 4K, connected like the first. */
export function FourKCard(): React.ReactNode {
  const fourk = useFourK();
  const setup = useSetupFourK();
  const link = useConnectFourK();
  const jobs = useJobs();
  const confirm = useConfirm();
  const toast = useToast();
  const navigate = useNavigate();
  const busy = jobs.data?.busy ?? false;

  async function install(data: FourK): Promise<void> {
    const ok = await confirm({
      body: (
        <>
          <p>
            Adds <code>{data.instance}</code> to <code>radarr_instances</code> in your Saltbox inventory and runs{' '}
            <code>sb install radarr</code>. Saltbox installs the new Radarr at{' '}
            <code>{data.instance}.&lt;your domain&gt;</code> and reinstalls the first one, which restarts.
          </p>
          <p>Nothing is downloaded yet: 4K copies are only added when you ask for them.</p>
        </>
      ),
      confirmLabel: 'Set up Radarr 4K',
      title: 'Set up a 4K Radarr?',
    });
    if (!ok) return;
    setup.mutate(undefined, {
      onError: (error) => toast({ body: error.message, title: 'Could not start the job', tone: 'danger' }),
      onSuccess: (job) => {
        toast({ href: `/activity/${job.id}`, linkLabel: 'Watch the log', title: 'Installing Radarr 4K', tone: 'info' });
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
          title: 'Radarr 4K connected',
          tone: (result.summary.error ?? 0) > 0 ? 'danger' : 'ok',
        }),
    });
  }

  const data = fourk.data;
  const step = data === undefined ? null : fourkStep(data);
  return (
    <section aria-labelledby="fourk-title" className="card stack-sm">
      <h2 className={styles['title']} id="fourk-title">
        <MonitorPlay aria-hidden="true" size={18} /> 4K copies
      </h2>
      <p className="muted small">
        Keep every film in 1080p, which plays everywhere without converting, and add a 4K copy only of the films you ask
        for. The 4K copies live in their own Radarr and folder, so the 1080p library is never touched.
      </p>
      {data === undefined ? (
        <p className="muted small">
          {fourk.isError ? `Could not read it: ${fourk.error.message}` : 'Reading your Radarr setup…'}
        </p>
      ) : step === 'radarr' ? (
        <p className="small">Install Radarr first: the 4K copies need a second Radarr beside it.</p>
      ) : step === 'install' ? (
        <div className="row">
          <p className="small">
            <strong>Step 1.</strong> A second Radarr for 4K, keeping its films in <code>{data.folder}</code>.
          </p>
          <span className="spacer" />
          <button
            className="primary small"
            disabled={busy || setup.isPending}
            onClick={() => void install(data)}
            type="button"
          >
            Set up Radarr 4K
          </button>
        </div>
      ) : step === 'starting' ? (
        <p className="small">
          Radarr 4K is installed and starting. Once it runs, this card connects it to your download apps.
        </p>
      ) : (
        <>
          <div className="row">
            <p className="small">
              <strong>{step === 'ready' ? 'Radarr 4K is connected.' : 'Step 2.'}</strong>{' '}
              {step === 'ready'
                ? `It keeps its films in ${data.folder}.`
                : 'Connect it like the first Radarr: its folder, download apps, indexers and Autoscan.'}
            </p>
            <span className="spacer" />
            {step === 'connect' ? (
              <button className="primary small" disabled={link.isPending} onClick={connectIt} type="button">
                {link.isPending ? <LoaderCircle aria-hidden="true" className="spin" size={14} /> : null}
                {link.isPending ? 'Connecting…' : 'Connect Radarr 4K'}
              </button>
            ) : null}
          </div>
          {step === 'ready' ? (
            <details className="small">
              <summary>Its connections</summary>
              <Connections tasks={data.connect?.tasks ?? []} />
            </details>
          ) : (
            <Connections tasks={data.connect?.tasks ?? []} />
          )}
          {step === 'ready' ? <AlreadyInMovies folder={data.folder} /> : null}
          {step === 'ready' ? <Films /> : null}
        </>
      )}
    </section>
  );
}
