import { ChevronLeft, RotateCw } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import { useAddDrive, useJobs, usePhysicalDisks } from '../api/queries';
import type { Drives, DriveUse, PhysicalDisk, SwapDrive } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { ErrorMessage, Loading } from '../components/query-state';
import styles from './add-drive-page.module.css';
import { PageHead } from './server-pages';

/** A size as drives are sold: 4 TB is 4,000,000,000,000 bytes. */
export function driveSize(bytes: number): string {
  return bytes >= 1e12 ? `${Number((bytes / 1e12).toFixed(1))} TB` : `${Math.round(bytes / 1e9)} GB`;
}

/** "Hard drive, 4 TB, serial ending 1A2B, /dev/sdd" */
export function driveLine(disk: SwapDrive): string {
  const kind = disk.kind === 'HDD' ? 'Hard drive' : disk.kind;
  return [
    `${disk.usb ? 'USB ' : ''}${disk.usb && disk.kind === 'HDD' ? 'hard drive' : kind}`,
    driveSize(disk.size),
    ...(disk.serial === '' ? [] : [`serial ending ${disk.code}`]),
    disk.path,
  ].join(' · ');
}

/** What a drive is best at, given what it is and whether there is a pool. */
export function suggestedUse(disk: PhysicalDisk, data: Drives): DriveUse | null {
  const order: DriveUse[] = disk.kind === 'HDD' ? ['pool', 'fast'] : ['fast', 'pool'];
  return order.find((use) => data.targets[use] !== null) ?? null;
}

function Choose({ data }: { data: Drives }): React.ReactNode {
  const free = data.disks.filter((disk) => disk.free_to_use);
  const [path, setPath] = useState<string | null>(null);
  const [use, setUse] = useState<DriveUse | null>(null);
  const add = useAddDrive();
  const jobs = useJobs();
  const confirm = useConfirm();
  const toast = useToast();
  const navigate = useNavigate();
  // One drive is the usual case: it is chosen already. A drive that is gone is not.
  const disk = free.find((d) => d.path === path) ?? (free.length === 1 ? free[0] : undefined);
  const chosen =
    use !== null && data.targets[use] !== null ? use : disk === undefined ? null : suggestedUse(disk, data);
  const target = chosen === null ? null : data.targets[chosen];

  async function start(drive: PhysicalDisk, purpose: DriveUse, mount: string): Promise<void> {
    const erases = drive.state === 'data';
    const ok = await confirm({
      body: (
        <>
          <p>
            <strong>{drive.model}</strong>
            <br />
            {driveLine(drive)}
          </p>
          {erases ? (
            <p>
              <strong>Everything on it is erased for good:</strong> {drive.contents.join(', ')}.
            </p>
          ) : (
            <p>It is empty. It is formatted as ext4.</p>
          )}
          <p>
            It is then mounted at <code>{mount}</code>, now and at every start
            {purpose === 'pool' ? (
              <>
                , and added to the pool at <code>{data.pool}</code> while your apps keep running
              </>
            ) : null}
            . If it is ever missing, the server still starts.
          </p>
        </>
      ),
      confirmLabel: erases ? 'Erase and add it' : 'Format and add it',
      title: erases ? 'Erase this drive?' : 'Format this drive?',
      tone: erases ? 'danger' : 'primary',
      ...(erases
        ? {
            typed: {
              expected: drive.code,
              label: (
                <>
                  To erase it, type {drive.serial === '' ? 'its name' : 'the last 4 characters of its serial number'}:{' '}
                  <strong>{drive.code}</strong>
                </>
              ),
            },
          }
        : {}),
    });
    if (!ok) return;
    add.mutate(
      {
        erase: erases ? drive.code : '',
        fingerprint: drive.fingerprint,
        path: drive.path,
        target: mount,
        use: purpose,
      },
      {
        onError: (error) => toast({ body: error.message, title: 'The drive was not touched', tone: 'danger' }),
        onSuccess: (job) => void navigate(`/activity/${job.id}`),
      },
    );
  }

  if (free.length === 0) {
    return (
      <p>
        <strong>No unused drive was found.</strong> Fit or plug in the drive, then check again. If it is fitted and
        still not here, look at its power and data cables.
      </p>
    );
  }
  return (
    <>
      <fieldset className={styles['choices']}>
        <legend>1. Choose the drive</legend>
        {free.map((d) => (
          <label className={styles['choice']} key={d.path}>
            <input checked={d === disk} name="drive" onChange={() => setPath(d.path)} type="radio" />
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
      <fieldset className={styles['choices']}>
        <legend>2. What it is for</legend>
        <label className={styles['choice']}>
          <input
            checked={chosen === 'pool'}
            disabled={data.targets.pool === null}
            name="use"
            onChange={() => setUse('pool')}
            type="radio"
          />
          <span>
            <strong>More room for films and shows</strong>
            <span className="muted small">
              {data.targets.pool === null
                ? 'This server has no mergerfs pool in /etc/fstab, so there is nothing to add it to.'
                : `Joins the pool at ${data.pool ?? ''}. Your apps see the extra space at once; nothing is moved.`}
            </span>
          </span>
        </label>
        <label className={styles['choice']}>
          <input
            checked={chosen === 'fast'}
            disabled={data.targets.fast === null}
            name="use"
            onChange={() => setUse('fast')}
            type="radio"
          />
          <span>
            <strong>A fast drive for work in progress</strong>
            <span className="muted small">
              For an SSD: stays out of the pool, then takes Plex&apos;s transcodes and unfinished downloads.
            </span>
          </span>
        </label>
      </fieldset>
      <div className="row">
        <button
          className="primary"
          disabled={
            disk === undefined || chosen === null || target === null || add.isPending || jobs.data?.busy === true
          }
          onClick={() => {
            if (disk !== undefined && chosen !== null && target !== null) void start(disk, chosen, target);
          }}
          type="button"
        >
          Add this drive
        </button>
        {jobs.data?.busy === true ? (
          <span className="muted small">A job is running; wait for it to finish.</span>
        ) : null}
      </div>
    </>
  );
}

/** Putting a new drive to use: choose it, say what it is for, confirm what is erased. */
export function AddDrivePage(): React.ReactNode {
  const drives = usePhysicalDisks();
  if (drives.isPending) return <Loading what="your drives" />;
  if (drives.isLoadingError) return <ErrorMessage error={drives.error} prefix="Drives" />;
  const { data } = drives;
  const busy = data.disks.filter((disk) => !disk.free_to_use);
  return (
    <div className="stack">
      <div>
        <Link className="button ghost small" to="/storage">
          <ChevronLeft aria-hidden="true" size={16} /> Storage
        </Link>
      </div>
      <PageHead title="Add a drive">Format a new drive and put it to use. Drives in use can&apos;t be chosen.</PageHead>
      <section aria-label="Unused drives" className="card stack-sm">
        <Choose data={data} />
        <div className="row">
          <button disabled={drives.isFetching} onClick={() => void drives.refetch()} type="button">
            <RotateCw aria-hidden="true" className={drives.isFetching ? 'spin' : ''} size={15} /> Check again
          </button>
        </div>
        <details className="small">
          <summary>Before you fit a drive</summary>
          <p>
            On many motherboards, a drive in an M.2 slot switches off one or two SATA ports. If another drive disappears
            after you fit one, move that drive&apos;s cable to another port; your motherboard&apos;s manual lists which
            ports are shared.
          </p>
        </details>
        <details className="small">
          <summary>Drives in use ({busy.length})</summary>
          <ul className={styles['busy']}>
            {busy.map((disk) => (
              <li key={disk.path}>
                <strong>{disk.model}</strong>
                <span className="muted">{driveLine(disk)}</span>
                <span>{disk.note}</span>
              </li>
            ))}
          </ul>
        </details>
      </section>
    </div>
  );
}
