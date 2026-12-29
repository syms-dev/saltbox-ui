import {
  ArrowUpCircle,
  CircleAlert,
  ChevronRight,
  CircleCheck,
  ExternalLink,
  Info,
  PackagePlus,
  Star,
  TriangleAlert,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import {
  useApps,
  useDoctor,
  useDrives,
  useJobs,
  useMedia,
  useOverview,
  useProblems,
  useResources,
  useSelf,
  useStartJob,
  useUpdates,
} from '../api/queries';
import type { App, Job } from '../api/types';
import { AppAvatar } from '../components/app-avatar';
import { useToast } from '../components/feedback';
import { Meter } from '../components/meter';
import { ErrorMessage, Loading } from '../components/query-state';
import { jobTitle } from '../components/shell';
import { StatusDot } from '../components/status-dot';
import { formatBytes, formatRelative, formatUptime } from '../format';
import { useContainerActions, useJobActions } from '../lib/actions';
import { usePins } from '../lib/pins';
import { appHealth, hostOf } from '../lib/status';
import { type Attention, type AttentionAction, attentionItems } from './home-attention';
import { MediaRow, mediaAttention } from './home-media';
import { doctorAttention } from './doctor-card';
import { driveAttention } from './drives-card';
import styles from './home-page.module.css';
import { problemAttention } from './problems-card';

export { attentionItems } from './home-attention';

const TONE_ICONS = {
  danger: <CircleAlert aria-hidden="true" size={20} />,
  info: <Info aria-hidden="true" size={20} />,
  warn: <TriangleAlert aria-hidden="true" size={20} />,
};

const TONE_RANK = { danger: 0, info: 2, warn: 1 } as const;

function ActionButton({ action, primary = false }: { action: AttentionAction; primary?: boolean }): React.ReactNode {
  const tone = primary ? 'small primary' : 'small';
  const containers = useContainerActions();
  const jobs = useJobActions();
  const start = useStartJob();
  const recent = useJobs();
  const toast = useToast();
  const busy = recent.data?.busy ?? false; // a second click while it runs would only be refused
  switch (action.kind) {
    case 'link':
    case 'logs':
      return (
        <Link className={`button ${tone}`} to={action.to}>
          {action.label}
        </Link>
      );
    case 'restart':
    case 'start':
      return (
        <button
          className={tone}
          disabled={containers.pending}
          onClick={() => void containers.run(action.container, action.kind)}
          type="button"
        >
          {action.label}
        </button>
      );
    case 'update':
      return (
        <button className={tone} disabled={busy} onClick={() => void jobs.updateApp(action.app)} type="button">
          {action.label}
        </button>
      );
    case 'updateAll':
      return (
        <button className={tone} disabled={busy} onClick={() => void jobs.updateAll(action.apps)} type="button">
          {action.label}
        </button>
      );
    case 'selfUpdate':
      return (
        <button className={tone} disabled={busy} onClick={() => void jobs.updateSelf()} type="button">
          {action.label}
        </button>
      );
    case 'reboot':
      return (
        <button className={tone} onClick={() => void jobs.reboot()} type="button">
          {action.label}
        </button>
      );
    case 'sbUpdate':
      return (
        <button className={tone} onClick={() => void jobs.updateSaltbox()} type="button">
          {action.label}
        </button>
      );
    case 'retry': {
      const job = recent.data?.jobs.find((j) => j.id === action.jobId);
      if (job === undefined || job.kind === 'validate') return null;
      return (
        <button
          className={tone}
          disabled={start.isPending || recent.data?.busy === true}
          onClick={() =>
            start.mutate(
              { kind: job.kind === 'update' ? 'update' : 'install', tags: job.tags },
              {
                onError: (error) => toast({ body: error.message, title: 'Could not start the job', tone: 'danger' }),
                onSuccess: (started) =>
                  toast({ href: `/activity/${started.id}`, title: `Running ${jobTitle(started)}`, tone: 'info' }),
              },
            )
          }
          type="button"
        >
          {action.label}
        </button>
      );
    }
  }
}

/** How many problems Home shows before "Show N more". */
const PROBLEMS_SHOWN = 3;

/**
 * What needs you, the most severe first: a few, one line each, then "Show N more".
 * Only the top problem's fix is a filled button (one main action per screen).
 */
export function ProblemList({ items }: { items: Attention[] }): React.ReactNode {
  const [all, setAll] = useState(false);
  const shown = all ? items : items.slice(0, PROBLEMS_SHOWN);
  const hidden = items.length - shown.length;
  return (
    <section aria-labelledby="problems-title" className={styles['problems']}>
      <h2 className="visually-hidden" id="problems-title">
        Needs attention
      </h2>
      <ul aria-label="Problems" className={styles['attention']}>
        {shown.map((item, index) => {
          // Two lines at most, with an ellipsis, when the full story is on the page the action opens.
          const opensPage = item.actions.some((action) => action.kind === 'link' || action.kind === 'logs');
          return (
            <li className={`${styles['item']} ${styles[item.tone]}`} key={item.id}>
              <span className={styles['itemIcon']}>{TONE_ICONS[item.tone]}</span>
              <div className={styles['itemText']}>
                <strong>{item.title}</strong>
                {item.detail === undefined ? null : (
                  <span className={`muted small ${opensPage ? styles['clamp'] : ''}`}>{item.detail}</span>
                )}
              </div>
              {item.actions.length === 0 ? null : (
                <div className={styles['itemActions']}>
                  {item.actions.map((action, at) => (
                    <ActionButton
                      action={action}
                      key={`${action.kind}:${action.label}`}
                      primary={index === 0 && at === 0}
                    />
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {hidden > 0 || all ? (
        <button aria-expanded={all} className="ghost" onClick={() => setAll((value) => !value)} type="button">
          {all ? 'Show fewer' : `Show ${hidden} more`}
        </button>
      ) : null}
    </section>
  );
}

/** Apps you open in the browser, pinned first; apps without a web page are on Apps. */
function Launcher({ apps: installed }: { apps: App[] }): React.ReactNode {
  const { isPinned, toggle } = usePins();
  const apps = installed.filter((app) => app.urls.length > 0);
  const id = (app: App): string => `${app.repo}/${app.role}`;
  const sorted = [...apps].sort(
    (a, b) => Number(isPinned(id(b))) - Number(isPinned(id(a))) || a.title.localeCompare(b.title),
  );
  return (
    <section aria-labelledby="launcher-title">
      <div className={styles['sectionHead']}>
        <h2 id="launcher-title">Your apps</h2>
        <span className="spacer" />
        <Link className="button small ghost" to="/apps/discover">
          <PackagePlus aria-hidden="true" size={16} /> Add apps
        </Link>
      </div>
      {apps.length === 0 ? (
        <div className="card empty">
          <p>No app with a web page is installed yet.</p>
          <Link className="button primary" to="/apps/discover">
            Browse the catalog
          </Link>
        </div>
      ) : (
        <ul className={styles['launcher']}>
          {sorted.map((app) => {
            const url = app.urls[0] ?? '';
            const health = appHealth(app);
            const pinned = isPinned(id(app));
            const body = (
              <>
                <AppAvatar role={app.role} title={app.title} />
                <span className={styles['tileText']}>
                  <span className={styles['tileTitle']}>{app.title}</span>
                  {health.tone === 'ok' ? null : <StatusDot health={health} />}
                </span>
                <ExternalLink aria-hidden="true" className={styles['tileOpen']} size={14} />
              </>
            );
            return (
              <li className={styles['tileWrap']} key={id(app)}>
                <a
                  aria-label={`Open ${app.title} (${hostOf(url)})`}
                  className={styles['tile']}
                  href={url}
                  rel="noreferrer"
                  target="_blank"
                  title={hostOf(url)}
                >
                  {body}
                </a>
                <button
                  aria-label={pinned ? `Unpin ${app.title}` : `Pin ${app.title}`}
                  aria-pressed={pinned}
                  className={`ghost icon small ${styles['pin']} ${pinned ? styles['pinned'] : ''}`}
                  onClick={() => toggle(id(app))}
                  type="button"
                >
                  <Star aria-hidden="true" fill={pinned ? 'currentColor' : 'none'} size={15} />
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** "6 updates available: 4 apps, Saltbox, Saltbox UI": one row, the details on Updates. */
export function updatesLine(apps: number, saltbox: boolean, self: boolean): string | null {
  const parts = [
    apps > 0 ? `${apps} app${apps === 1 ? '' : 's'}` : '',
    saltbox ? 'Saltbox' : '',
    self ? 'Saltbox UI' : '',
  ].filter((part) => part !== '');
  const total = apps + Number(saltbox) + Number(self);
  if (total === 0) return null;
  return `${total} update${total === 1 ? '' : 's'} available: ${parts.join(', ')}`;
}

function UpdatesRow({ apps }: { apps: App[] | undefined }): React.ReactNode {
  const updates = useUpdates();
  const self = useSelf();
  if (apps === undefined) return null; // no count at all rather than a wrong one while apps load
  const line = updatesLine(
    apps.filter((app) => app.update_available).length,
    (updates.data?.repos ?? []).some((repo) => repo.status === 'update'),
    self.data?.update_available === true,
  );
  if (line === null) return null;
  return (
    <section aria-label="Updates" className={styles['updatesRow']}>
      <ArrowUpCircle aria-hidden="true" className={styles['updatesIcon']} size={20} />
      <span className={styles['updatesText']}>{line}</span>
      <Link className="button small" to="/updates">
        Review updates
      </Link>
    </section>
  );
}

/** Time spent waiting on disks worth mentioning beside the CPU figure. */
const IOWAIT_NOTE = 10;

type FigureProps = { children?: React.ReactNode; label: string; to: string; value: React.ReactNode };

/** One figure in the strip at the top of Home; each leads to the page with the detail. */
function Figure({ children, label, to, value }: FigureProps): React.ReactNode {
  return (
    <Link className={styles['figure']} to={to}>
      <span className={styles['figureLabel']}>
        {label} <ChevronRight aria-hidden="true" size={14} />
      </span>
      <span className={styles['figureValue']}>{value}</span>
      {children}
    </Link>
  );
}

/** The server at a glance: how long it has been up, and how full its CPU, memory and disks are. */
function ServerStrip(): React.ReactNode {
  const overview = useOverview();
  const resources = useResources();
  const host = resources.data?.host;
  const data = overview.data;
  // The pool the media lives on is the biggest disk; that is the one that fills up.
  const disk = [...(data?.host.disks ?? [])].sort((a, b) => b.total - a.total)[0];
  // How busy the CPUs are. The load average is not it: processes waiting on a slow disk or an
  // rclone mount raise the load while the CPUs sit idle.
  const cpu = host?.cpu_percent ?? null;
  const iowait = host?.iowait_percent ?? null;
  const memory = host?.memory_percent ?? null;
  return (
    <section aria-label="Server at a glance" className={styles['strip']}>
      <Figure
        label="Server"
        to="/health"
        value={host?.uptime == null ? '…' : `Up ${formatUptime(host.uptime).split(',')[0] ?? ''}`}
      >
        <span className={styles['figureSub']}>
          {data?.containers.available === true
            ? `${data.containers.running} of ${data.containers.total} containers running`
            : 'Container status unavailable'}
        </span>
      </Figure>
      <Figure label="CPU" to="/health" value={cpu === null ? '…' : `${Math.round(cpu)}%`}>
        {cpu === null ? null : <Meter label={`CPU ${Math.round(cpu)}% busy`} percent={Math.round(cpu)} />}
        <span className={styles['figureSub']}>
          {iowait !== null && iowait >= IOWAIT_NOTE ? `${Math.round(iowait)}% waiting on disks` : 'busy'}
        </span>
      </Figure>
      <Figure label="Memory" to="/health" value={memory === null ? '…' : `${Math.round(memory)}%`}>
        {memory === null ? null : <Meter label={`Memory ${Math.round(memory)}% used`} percent={Math.round(memory)} />}
        {host === undefined ? null : (
          <span className={styles['figureSub']}>
            {formatBytes(host.memory_used)} of {formatBytes(host.memory_total)}
          </span>
        )}
      </Figure>
      <Figure label="Storage" to="/storage" value={disk === undefined ? '…' : `${disk.percent}%`}>
        {disk === undefined ? null : <Meter label={`${disk.path} ${disk.percent}% used`} percent={disk.percent} />}
        {disk === undefined ? null : <span className={styles['figureSub']}>of {formatBytes(disk.total)}</span>}
      </Figure>
    </section>
  );
}

function ActivityCard({ jobs }: { jobs: Job[] }): React.ReactNode {
  if (jobs.length === 0) return null; // an empty card says nothing on a dashboard
  return (
    <section aria-labelledby="activity-title" className="card">
      <div className={styles['sectionHead']}>
        <h2 id="activity-title">Recent activity</h2>
        <span className="spacer" />
        <Link className="small" to="/activity">
          All
        </Link>
      </div>
      {
        <ul className={styles['plain']}>
          {jobs.slice(0, 3).map((job) => (
            <li className={styles['jobLine']} key={job.id}>
              <StatusDot
                health={{
                  label: job.status,
                  tone:
                    job.status === 'succeeded'
                      ? 'ok'
                      : job.status === 'failed'
                        ? 'danger'
                        : job.status === 'running'
                          ? 'warn'
                          : 'muted',
                }}
                showLabel={false}
              />
              <Link className={styles['jobName']} to={`/activity/${job.id}`}>
                {jobTitle(job)}
              </Link>
              <span className="muted small">{formatRelative(job.started_at)}</span>
            </li>
          ))}
        </ul>
      }
    </section>
  );
}

/** The overview refreshes every 15 s; after three misses the figures are called out of date. */
const STALE_AFTER_MS = 45_000;

/** When Home last heard from the server, and whether that is too long ago. */
export function freshness(updatedAt: number, now: number): { label: string; stale: boolean } {
  const stale = updatedAt > 0 && now - updatedAt > STALE_AFTER_MS;
  const when = formatRelative(updatedAt / 1000, now); // it takes seconds; React Query gives milliseconds
  return stale
    ? { label: `Not updated since ${when}: is the server reachable?`, stale }
    : { label: `Updated ${when}`, stale };
}

export function HomePage(): React.ReactNode {
  const overview = useOverview();
  const apps = useApps();
  const media = useMedia();
  const problems = useProblems();
  const drives = useDrives();
  const doctor = useDoctor();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(timer);
  }, []);
  if (overview.isPending) return <Loading what="your server" />;
  if (overview.isLoadingError) return <ErrorMessage error={overview.error} prefix="Home" />;
  const data = overview.data;
  const installed = (apps.data ?? []).filter((app) => app.installed);
  // Problems only: updates (the "info" items) are one row of their own below.
  const needs = [
    ...driveAttention(drives.data),
    ...mediaAttention(media.data),
    ...attentionItems(data, apps.data ?? []),
    ...problemAttention(problems.data),
    ...doctorAttention(doctor.data),
  ]
    .filter((item) => item.tone !== 'info')
    .sort((a, b) => TONE_RANK[a.tone] - TONE_RANK[b.tone]); // the most severe first; ties keep their order
  const fresh = freshness(overview.dataUpdatedAt, now);
  const mediaFresh = freshness(media.dataUpdatedAt, now);
  return (
    <div className="stack">
      <header className={styles['hero']}>
        <div className={`${styles['heroIcon']} ${needs.length > 0 ? styles['heroBad'] : styles['heroGood']}`}>
          {needs.length > 0 ? (
            <CircleAlert aria-hidden="true" size={28} />
          ) : (
            <CircleCheck aria-hidden="true" size={28} />
          )}
        </div>
        <div>
          <h1 className={styles['heroTitle']}>
            {needs.length > 0
              ? `${needs.length} problem${needs.length === 1 ? ' needs' : 's need'} you`
              : 'Everything is running'}
          </h1>
          <p className={fresh.stale ? styles['stale'] : 'muted small'} role={fresh.stale ? 'status' : undefined}>
            {fresh.label}
          </p>
        </div>
      </header>

      <ServerStrip />

      {needs.length === 0 ? null : <ProblemList items={needs} />}

      <UpdatesRow apps={apps.data === undefined ? undefined : installed} />

      <MediaRow
        media={media.data}
        {...(mediaFresh.stale ? { stale: `Media: ${mediaFresh.label.replace(/^Not/, 'not')}` } : {})}
      />

      <Launcher apps={installed} />

      <ActivityCard jobs={data.jobs.recent} />
    </div>
  );
}
