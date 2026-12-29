import { Check } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

import { useFastDrive, useJobs, usePhysicalDisks } from '../api/queries';
import type { FastDriveJob } from '../api/queries';
import type { FastDrive } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import styles from './add-drive-page.module.css';

const JOBS: Record<FastDriveJob['job'], { body: (drive: FastDrive) => React.ReactNode; what: string; why: string }> = {
  incomplete: {
    body: (drive) => (
      <p>
        SABnzbd downloads and unpacks in <code>{drive.mount}/incomplete</code> from now on, then moves the finished file
        to where it goes today. Only possible while its queue is empty.
      </p>
    ),
    what: 'Unfinished downloads (SABnzbd)',
    why: 'Downloading and unpacking stops slowing down the drives your films play from',
  },
  transcodes: {
    body: (drive) => (
      <p>
        Plex converts video in <code>{drive.mount}/transcodes</code> from now on. Plex is rebuilt with{' '}
        <code>sb install plex</code>, so anything playing stops for a minute or two.
      </p>
    ),
    what: "Plex's transcodes",
    why: 'Converting video for a device writes a lot, all the time it plays',
  },
};

/** Fast drives of their own, and the jobs each can take. Nothing at all without one. */
export function FastDrivesCard(): React.ReactNode {
  const drives = usePhysicalDisks();
  const give = useFastDrive();
  const jobs = useJobs();
  const confirm = useConfirm();
  const toast = useToast();
  const navigate = useNavigate();
  const fast = drives.data?.fast ?? [];
  if (fast.length === 0) return null;

  async function start(drive: FastDrive, job: FastDriveJob['job']): Promise<void> {
    const ok = await confirm({
      body: JOBS[job].body(drive),
      confirmLabel: 'Move it there',
      title: `${JOBS[job].what} on ${drive.mount}?`,
    });
    if (!ok) return;
    give.mutate(
      { job, mount: drive.mount },
      {
        onError: (error) => toast({ body: error.message, title: 'Nothing was changed', tone: 'danger' }),
        onSuccess: (result) => {
          if (result.job !== null) void navigate(`/activity/${result.job.id}`);
          else toast({ title: `SABnzbd now works on ${drive.mount}`, tone: 'ok' });
        },
      },
    );
  }

  return (
    <section aria-labelledby="fast-title" className="card stack-sm">
      <h2 id="fast-title">Fast drives</h2>
      {fast.map((drive) => (
        <div key={drive.mount}>
          <p>
            <code>{drive.mount}</code> <span className="muted small">{drive.model}</span>
          </p>
          <ul aria-label={`Jobs for ${drive.mount}`} className={styles['jobs']}>
            {(['transcodes', 'incomplete'] as const)
              .filter((job) => drive[job] !== null)
              .map((job) => (
                <li key={job}>
                  <span>
                    <strong>{JOBS[job].what}</strong>
                    <span className="muted small">{JOBS[job].why}</span>
                  </span>
                  {drive[job] === true ? (
                    <span className={`small ${styles['state']}`}>
                      <Check aria-hidden="true" size={16} /> Here
                    </span>
                  ) : (
                    <button
                      aria-label={`Put ${JOBS[job].what} on ${drive.mount}`}
                      className="small"
                      disabled={give.isPending || jobs.data?.busy === true}
                      onClick={() => void start(drive, job)}
                      type="button"
                    >
                      Move here
                    </button>
                  )}
                </li>
              ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
