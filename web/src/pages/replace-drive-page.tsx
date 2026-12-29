import { ChevronLeft, RotateCw } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import { useBeginSwap, useDrives, useDriveSwap, useJobs, usePhysicalDisks, useSwapStep } from '../api/queries';
import type { SwapStep } from '../api/queries';
import type { Drives, DriveSwap, PhysicalDisk } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { ErrorMessage, Loading } from '../components/query-state';
import { driveLine, driveSize } from './add-drive-page';
import styles from './add-drive-page.module.css';
import { StepList } from './fourk-card';
import type { SetupStep } from './fourk-card';
import setupStyles from './recyclarr-card.module.css';
import { PageHead } from './server-pages';

/** "about 3 h 20 min", from bytes left and the speed so far. */
export function copyTimeLeft(swap: DriveSwap): string | null {
  if (swap.speed === undefined || swap.speed <= 0) return null;
  const minutes = Math.ceil((swap.total - swap.copied) / swap.speed / 60);
  if (minutes <= 1) return 'about a minute';
  const hours = Math.floor(minutes / 60);
  return hours === 0 ? `about ${minutes} min` : `about ${hours} h ${minutes % 60} min`;
}

const sentence = (text: string): string => `${text.charAt(0).toUpperCase()}${text.slice(1).replace(/\.$/, '')}.`;

export function swapSteps(swap: DriveSwap): SetupStep[] {
  return [
    {
      detail: 'Everything keeps running while it copies, and it carries on after a restart. You can close this page.',
      done: swap.phase !== 'copying',
      label: 'Copy to the new drive',
    },
    {
      detail:
        'Stops the apps that use your files, copies what changed since, compares the two drives and changes them over. Usually minutes; pick a time when nobody is watching.',
      done: swap.phase === 'done',
      label: 'Change over',
    },
    {
      detail: `Turn the server off before taking it out. It still has all its files, so keep it until you are sure everything plays.`,
      done: false,
      label: 'Take the old drive out',
    },
  ];
}

function Progress({ swap }: { swap: DriveSwap }): React.ReactNode {
  const step = useSwapStep();
  const jobs = useJobs();
  const confirm = useConfirm();
  const toast = useToast();
  const navigate = useNavigate();
  const steps = swapSteps(swap);
  const left = copyTimeLeft(swap);
  const missing = swap.missing_count ?? 0;
  const busy = step.isPending || swap.active || jobs.data?.busy === true;

  function go(body: SwapStep): void {
    step.mutate(body, {
      onError: (error) => toast({ body: error.message, title: 'Nothing was changed', tone: 'danger' }),
      onSuccess: (answer) => {
        if (answer.job !== null && answer.job !== undefined) void navigate(`/activity/${answer.job.id}`);
      },
    });
  }

  async function finish(accept: boolean): Promise<void> {
    const ok = await confirm({
      body: (
        <>
          <p>
            Plex, Sonarr, Radarr and the other apps that use your files stop, and start again when it is done. Anything
            playing stops too.
          </p>
          <p>If anything goes wrong, the old drive goes back by itself. It is not erased.</p>
          {accept ? (
            <p>
              <strong>
                {missing} file{missing === 1 ? '' : 's'} will be missing afterwards.
              </strong>{' '}
              They stay on the old drive.
            </p>
          ) : null}
        </>
      ),
      confirmLabel: accept ? 'Change over without them' : 'Change over',
      title: `Change ${swap.mount} over to the new drive?`,
      tone: accept ? 'danger' : 'primary',
    });
    if (ok) go({ accept_missing: accept, step: 'finish' });
  }

  async function cancel(): Promise<void> {
    const ok = await confirm({
      body: <p>The old drive stays in use, as it is now. What was copied stays on the new drive until you add it.</p>,
      confirmLabel: 'Stop replacing it',
      title: 'Stop replacing this drive?',
      tone: 'danger',
    });
    if (ok) go({ step: 'cancel' });
  }

  return (
    <section aria-label="Replacing a drive" className="card stack-sm">
      <dl className={styles['pair']}>
        {[
          { drive: swap.old, label: `Old drive, ${swap.mount}` },
          { drive: swap.new, label: 'New drive' },
        ].map(({ drive, label }) => (
          <div key={label}>
            <dt className="muted small">{label}</dt>
            <dd>
              <strong>{drive.model}</strong>
              <span className="muted small">{driveLine(drive)}</span>
            </dd>
          </div>
        ))}
      </dl>
      <div className={setupStyles['setup']}>
        <StepList current={steps.findIndex((s) => !s.done)} label="Replacing a drive" steps={steps} />
        {swap.phase === 'copying' ? (
          <>
            <progress
              aria-label="Copied"
              className={styles['copied']}
              max={Math.max(1, swap.total)}
              value={swap.copied}
            />
            <p className="small">
              {driveSize(swap.copied)} of {driveSize(swap.total)} copied
              {swap.active && left !== null ? `, ${left} left` : ''}
            </p>
          </>
        ) : null}
        {swap.phase === 'finishing' ? (
          <p className="small">
            Changing over now. <Link to="/activity">Watch the log</Link>
          </p>
        ) : null}
        {swap.error === undefined ? null : <p className="note warn small">{sentence(swap.error)}</p>}
        {swap.unreadable === undefined || swap.unreadable === '' || swap.phase === 'done' ? null : (
          <p className="note warn small">
            Some files could not be read from the old drive. Changing over tries them again and lists any that are still
            missing before it changes anything.
          </p>
        )}
        {missing > 0 && swap.phase === 'copied' ? (
          <details className="small">
            <summary>
              {missing} file{missing === 1 ? '' : 's'} not copied
            </summary>
            <ul className={styles['busy']}>
              {(swap.missing ?? []).slice(0, 50).map((name) => (
                <li key={name}>
                  <code>{name}</code>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        {(swap.not_started ?? []).length > 0 ? (
          <p className="note warn small">
            These apps did not start again: {(swap.not_started ?? []).join(', ')}. Start them from Apps.
          </p>
        ) : null}
        <div className="row">
          {swap.phase === 'copying' && swap.error !== undefined ? (
            <button className="primary" disabled={busy} onClick={() => go({ step: 'again' })} type="button">
              Carry on copying
            </button>
          ) : null}
          {swap.phase === 'copied' ? (
            <button className="primary" disabled={busy} onClick={() => void finish(false)} type="button">
              {missing > 0 ? 'Try again' : 'Change over'}
            </button>
          ) : null}
          {swap.phase === 'copied' && missing > 0 && missing === (swap.missing ?? []).length ? (
            <button className="danger" disabled={busy} onClick={() => void finish(true)} type="button">
              Change over without {missing === 1 ? 'it' : 'them'}
            </button>
          ) : null}
          {swap.phase === 'done' ? (
            <button className="primary" disabled={step.isPending} onClick={() => go({ step: 'clear' })} type="button">
              The old drive is out
            </button>
          ) : null}
          {swap.phase === 'copying' || swap.phase === 'copied' ? (
            <button disabled={step.isPending} onClick={() => void cancel()} type="button">
              Stop replacing it
            </button>
          ) : null}
        </div>
      </div>
    </section>
  );
}

function Choose({ data }: { data: Drives }): React.ReactNode {
  const health = useDrives();
  const begin = useBeginSwap();
  const confirm = useConfirm();
  const toast = useToast();
  const [mount, setMount] = useState<string | null>(null);
  const [path, setPath] = useState<string | null>(null);

  const failing = new Set((health.data?.drives ?? []).filter((d) => !d.healthy).map((d) => d.serial));
  const olds = data.replaceable.flatMap((entry) => {
    const disk = data.disks.find((d) => d.path === entry.path);
    return disk === undefined ? [] : [{ ...entry, disk, failing: disk.serial !== '' && failing.has(disk.serial) }];
  });
  const news = data.disks.filter((disk) => disk.free_to_use);
  // The one that fails is most likely the one to replace.
  const sick = olds.filter((entry) => entry.failing);
  const old =
    olds.find((entry) => entry.mount === mount) ??
    (sick.length === 1 ? sick[0] : olds.length === 1 ? olds[0] : undefined);
  const fresh = news.find((d) => d.path === path) ?? (news.length === 1 ? news[0] : undefined);

  async function start(drive: PhysicalDisk, from: (typeof olds)[number]): Promise<void> {
    const erases = drive.state === 'data';
    const ok = await confirm({
      body: (
        <>
          <p>
            <strong>The new drive is erased:</strong> {drive.model}, {driveLine(drive)}.
            {erases ? ` It has something on it now: ${drive.contents.join(', ')}.` : ' It is empty.'}
          </p>
          <p>
            Then everything on {from.disk.model} is copied to it. The old drive is only read, and your apps keep
            running. Nothing changes over until you say so.
          </p>
        </>
      ),
      confirmLabel: erases ? 'Erase and copy' : 'Format and copy',
      title: `Replace ${from.mount}?`,
      tone: erases ? 'danger' : 'primary',
      ...(erases
        ? {
            typed: {
              expected: drive.code,
              label: (
                <>
                  To erase the new drive, type{' '}
                  {drive.serial === '' ? 'its name' : 'the last 4 characters of its serial number'}:{' '}
                  <strong>{drive.code}</strong>
                </>
              ),
            },
          }
        : {}),
    });
    if (!ok) return;
    begin.mutate(
      { erase: erases ? drive.code : '', fingerprint: drive.fingerprint, mount: from.mount, path: drive.path },
      { onError: (error) => toast({ body: error.message, title: 'Neither drive was touched', tone: 'danger' }) },
    );
  }

  if (olds.length === 0) {
    return <p>No drive here can be replaced: none is mounted under /mnt with a line of its own in /etc/fstab.</p>;
  }
  return (
    <>
      <fieldset className={styles['choices']}>
        <legend>1. The drive to replace</legend>
        {olds.map((entry) => (
          <label className={styles['choice']} key={entry.mount}>
            <input checked={entry === old} name="old" onChange={() => setMount(entry.mount)} type="radio" />
            <span>
              <strong>{entry.disk.model}</strong>
              <span className="muted small">{driveLine(entry.disk)}</span>
              <span className="small">
                {entry.mount}
                {entry.used > 0 ? `, ${driveSize(entry.used)} on it` : ''}
              </span>
              {entry.failing ? <span className="small">Scrutiny says it is failing</span> : null}
            </span>
          </label>
        ))}
      </fieldset>
      {news.length === 0 ? (
        <p>
          <strong>2. Fit the new drive.</strong> No unused drive was found. Both have to be connected at the same time;
          a USB dock works for the copy.
        </p>
      ) : (
        <fieldset className={styles['choices']}>
          <legend>2. The new drive</legend>
          {news.map((d) => (
            <label className={styles['choice']} key={d.path}>
              <input checked={d === fresh} name="new" onChange={() => setPath(d.path)} type="radio" />
              <span>
                <strong>{d.model}</strong>
                <span className="muted small">{driveLine(d)}</span>
                <span className="small">
                  {d.state === 'blank' ? 'Empty' : `Has something on it: ${d.contents.join(', ')}`}
                </span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="row">
        <button
          className="primary"
          disabled={old === undefined || fresh === undefined || begin.isPending}
          onClick={() => {
            if (old !== undefined && fresh !== undefined) void start(fresh, old);
          }}
          type="button"
        >
          Start copying
        </button>
      </div>
    </>
  );
}

/** Replacing a drive: choose the two, copy, change over, take the old one out. */
export function ReplaceDrivePage(): React.ReactNode {
  const drives = usePhysicalDisks();
  const swap = useDriveSwap();
  if (drives.isPending || swap.isPending) return <Loading what="your drives" />;
  if (drives.isLoadingError) return <ErrorMessage error={drives.error} prefix="Drives" />;
  if (swap.isLoadingError) return <ErrorMessage error={swap.error} prefix="Drives" />;
  const current = swap.data.swap;
  return (
    <div className="stack">
      <div>
        <Link className="button ghost small" to="/storage">
          <ChevronLeft aria-hidden="true" size={16} /> Storage
        </Link>
      </div>
      <PageHead title="Replace a drive">
        Copy an old or failing drive to a new one, then change them over. The old drive is never erased.
      </PageHead>
      {current !== null ? (
        <Progress swap={current} />
      ) : (
        <section aria-label="Choose the drives" className="card stack-sm">
          <Choose data={drives.data} />
          <div className="row">
            <button disabled={drives.isFetching} onClick={() => void drives.refetch()} type="button">
              <RotateCw aria-hidden="true" className={drives.isFetching ? 'spin' : ''} size={15} /> Check again
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
