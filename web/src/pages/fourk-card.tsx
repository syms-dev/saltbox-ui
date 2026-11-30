import { LoaderCircle, MonitorPlay } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

import { useConnectFourK, useFourK, useJobs, useSetupFourK } from '../api/queries';
import type { FourK } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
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
          <ul aria-label="Radarr 4K connections" className={connect['tasks']}>
            {(data.connect?.tasks ?? []).map((task) => (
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
        </>
      )}
    </section>
  );
}
