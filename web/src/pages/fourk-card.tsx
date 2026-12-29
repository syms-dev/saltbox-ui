import { Check, LoaderCircle, MonitorPlay, Search } from 'lucide-react';
import { useDeferredValue, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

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
import type { FoundFilm, FourK, FourKFilm, FourKSyncResult, MoveProgress, SetupTask } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { formatBytes, formatSpeed } from '../format';
import { ICONS, LABELS } from './connect-page';
import connect from './connect-page.module.css';
import { BackToLibrary, CardTitle } from './library-back';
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

/** "about 1 h 20 min": a time left, rounded the way people say it. */
export function timeLeft(seconds: number): string {
  if (seconds < 60) return 'under a minute';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return `about ${hours} h${rest === 0 ? '' : ` ${rest} min`}`;
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** How a run of moves is going: done of total, the film moving now, and the time left. */
export function Moving({
  app = 'Radarr 4K',
  at,
  noun = 'film',
  progress,
  to = '4K',
}: {
  app?: string;
  at?: number;
  noun?: string;
  progress: MoveProgress;
  to?: string;
}): React.ReactNode {
  const { current, done, total, waiting } = progress;
  const [clock, setClock] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  const now = at ?? clock;
  const since = current?.started == null ? null : Math.max(0, now / 1000 - current.started);
  return (
    <div aria-label={`Moving to ${to}`} className={styles['setup']} role="group">
      <p className="small">
        <strong>
          Moving to {to}: {done} of {total} done
        </strong>
      </p>
      <progress
        aria-label={`${done} of ${total} ${noun}s moved`}
        className={styles['progress']}
        max={total}
        value={done}
      />
      {current === null ? (
        <p className="muted small">Waiting for {app} to carry on.</p>
      ) : (
        <p className="small">
          Now: {current.title} ({formatBytes(current.size)})
          {since === null ? '' : `, for ${timeLeft(since).replace('about ', '')}`}
        </p>
      )}
      <p className="muted small">
        {waiting > 0 ? `${waiting} waiting: ${app} moves one ${noun} at a time. ` : ''}
        {progress.seconds_left === null || progress.bytes_per_second === null
          ? `The time left shows once the first ${noun} has moved.`
          : `${sentence(timeLeft(progress.seconds_left))} left, at ${formatSpeed(progress.bytes_per_second)} (the speed of the moves so far).`}
      </p>
    </div>
  );
}

/** 4K files already in the 1080p library: move them to Radarr 4K, and get 1080p instead. */
function AlreadyInMovies({ folder, primary }: { folder: string; primary: boolean }): React.ReactNode {
  const found = useFourKFound();
  const move = useMoveFourK();
  const confirm = useConfirm();
  const toast = useToast();
  const data = found.data;
  if (data === undefined) return null;
  const ready = data.films.filter((film) => film.blocked === '');
  if (data.films.length === 0 && data.moving === 0 && data.failed.length === 0 && (data.unmeasured ?? 0) === 0) {
    return null;
  }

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
      <h3 className={styles['section']}>4K files still in Movies</h3>
      <p className="muted small">
        These films are 4K but sit in the 1080p library, so Plex converts them for everyone watching remotely.
      </p>
      {data.progress == null ? null : <Moving progress={data.progress} />}
      {(data.unmeasured ?? 0) === 0 ? null : (
        <p className="muted small">
          Radarr hasn&apos;t measured {data.unmeasured} of your films, so a 4K one among them whose name doesn&apos;t
          say 2160p can&apos;t be found yet. In Radarr, turn on Analyse video files (Settings, Media Management, with
          advanced settings shown); it measures them over the next day.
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
                  {film.year ?? ''} ·{' '}
                  {(film.resolution ?? '') === '' ? film.quality : (film.resolution ?? '').replace('x', '×')} ·{' '}
                  {formatBytes(film.size)}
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
            className={primary ? 'primary small' : 'small'}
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
      <h3 className={styles['section']}>Your films in 4K</h3>
      <p className="muted small">
        Add 4K to a film and Radarr 4K searches for it{data?.profile == null ? '' : ` (profile ${data.profile})`}.
      </p>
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
                  className="small"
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

/** An added app's steps from Connect apps, each with where it stands. */
export function Connections({ app, tasks }: { app: string; tasks: SetupTask[] }): React.ReactNode {
  return (
    <ul aria-label={`${app} connections`} className={connect['tasks']}>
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

export type SetupStep = { detail: string; done: boolean; label: string };

/** Setting something up, step by step: the one to take now, by name, and which are done. */
export function StepList({
  current,
  label,
  steps,
}: {
  current: number;
  label: string;
  steps: SetupStep[];
}): React.ReactNode {
  return (
    <>
      <p className="small">
        <strong>
          Step {current + 1} of {steps.length}: {steps[current]?.label}
        </strong>
      </p>
      <ol aria-label={label} className={styles['steps']}>
        {steps.map((s, index) => (
          <li
            aria-current={index === current ? 'step' : undefined}
            className={s.done ? styles['done'] : ''}
            key={s.label}
          >
            {s.done ? <Check aria-hidden="true" size={16} /> : <span aria-hidden="true">{index + 1}</span>} {s.label}
            <span className="visually-hidden">{s.done ? ' (done)' : index === current ? ' (now)' : ''}</span>
          </li>
        ))}
      </ol>
      <p className="muted small">{steps[current]?.detail}</p>
    </>
  );
}

/** The three steps to 4K copies, and which are done. */
export function setupSteps(data: FourK, step: Step | null, profile: string | null): SetupStep[] {
  const installed = data.listed && data.installed;
  return [
    {
      detail: `A second Radarr, keeping its films in ${data.folder}. Your first Radarr restarts while it installs.`,
      done: installed,
      label: 'Set up Radarr 4K',
    },
    {
      detail:
        step === 'starting'
          ? 'Radarr 4K is installed and starting. Once it runs, connect it here.'
          : 'Its folder, download apps, indexers and Autoscan, like the first Radarr.',
      done: step === 'ready',
      label: 'Connect it',
    },
    {
      detail:
        profile === null
          ? 'Radarr 4K gets the 2160p profiles when you save and sync Quality profiles.'
          : `New copies get Radarr 4K's own "${profile}" profile until you save and sync Quality profiles; it then gets the TRaSH Guides 4K one.`,
      done: profile !== null && TRASH_UHD.includes(profile),
      label: 'Give it the 4K profile',
    },
  ];
}

/** 4K copies, step by step. This step: a second Radarr for 4K, connected like the first. */
export function FourKCard({ page = false }: { page?: boolean } = {}): React.ReactNode {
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
  const ready = step === 'ready';
  // The profile new copies get; shared with the film list below (same query).
  const films = useFourKFilms('', ready);
  const steps = data === undefined ? [] : setupSteps(data, step, films.data?.profile ?? null);
  const current = steps.findIndex((s) => !s.done);
  return (
    <>
      {page ? <BackToLibrary /> : null}
      <section aria-labelledby="fourk-title" className="card stack-sm">
        <CardTitle className={styles['title']} id="fourk-title" page={page}>
          <MonitorPlay aria-hidden="true" size={18} /> 4K copies
        </CardTitle>
        <p className="muted small">
          Every film in 1080p, which plays everywhere without converting, and a 4K copy only of the films you choose.
        </p>
        <details className="small">
          <summary>How it works</summary>
          <ul className={styles['how']}>
            <li>4K copies live in their own Radarr (Radarr 4K) and folder; the 1080p library is never touched.</li>
            <li>
              A film gets a 4K copy when you add it here, or tag it <code>4k</code> in Radarr (picked up within 15
              minutes).
            </li>
            <li>Removing it deletes the 4K copy and its files, after asking. Never the 1080p film.</li>
            <li>Only copies added here are ever removed: 4K films added another way stay.</li>
          </ul>
        </details>
        {data === undefined ? (
          <p className="muted small">
            {fourk.isError ? `Could not read it: ${fourk.error.message}` : 'Reading your Radarr setup…'}
          </p>
        ) : step === 'radarr' ? (
          <p className="small">Install Radarr first: the 4K copies need a second Radarr beside it.</p>
        ) : (
          <>
            {current === -1 ? (
              <p className="small">
                <strong>Radarr 4K is ready.</strong> Its films go to <code>{data.folder}</code>.
              </p>
            ) : (
              <div className={styles['setup']}>
                <StepList current={current} label="Setting up 4K copies" steps={steps} />
                {step === 'install' ? (
                  <button
                    className="primary"
                    disabled={busy || setup.isPending}
                    onClick={() => void install(data)}
                    type="button"
                  >
                    Set up Radarr 4K
                  </button>
                ) : step === 'connect' ? (
                  <button className="primary" disabled={link.isPending} onClick={connectIt} type="button">
                    {link.isPending ? <LoaderCircle aria-hidden="true" className="spin" size={16} /> : null}
                    {link.isPending ? 'Connecting…' : 'Connect Radarr 4K'}
                  </button>
                ) : step === 'ready' ? (
                  <Link className="button primary" to="/library/profiles">
                    Set the 4K profile
                  </Link>
                ) : null}
              </div>
            )}
            {data.connect === null ? null : (
              <details className="small" open={step === 'connect'}>
                <summary>Radarr 4K&apos;s connections</summary>
                <Connections app="Radarr 4K" tasks={data.connect.tasks} />
              </details>
            )}
            {ready ? <AlreadyInMovies folder={data.folder} primary={current === -1} /> : null}
            {ready ? <Films /> : null}
          </>
        )}
      </section>
    </>
  );
}
