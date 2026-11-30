import { HeartPulse, RefreshCw, RotateCcw, Wrench } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';

import { useDismiss, useDoctor, useFixDoctor, useRefreshDoctor } from '../api/queries';
import type { Doctor, DoctorFinding } from '../api/types';
import { useConfirm, useToast } from '../components/feedback';
import { formatRelative } from '../format';
import type { Attention } from './home-attention';
import styles from './problems-card.module.css';

const SEVERITY: Record<DoctorFinding['severity'], string> = {
  danger: 'Urgent',
  info: 'Note',
  warn: 'Needs fixing',
};

const ISSUE_CLASS: Record<DoctorFinding['severity'], string> = {
  danger: 'danger',
  info: 'minor',
  warn: 'problem',
};

/** Findings not dismissed, the urgent first (the daemon already orders them). */
export function openFindings(doctor: Doctor | undefined): DoctorFinding[] {
  return (doctor?.findings ?? []).filter((finding) => !finding.dismissed);
}

/** Each open finding belongs on Home, with the way to its fix. */
export function doctorAttention(doctor: Doctor | undefined): Attention[] {
  return openFindings(doctor).map((finding) => ({
    actions: [
      { kind: 'link' as const, label: finding.fix === null ? 'What to do' : 'See the fix', to: '/health#doctor' },
    ],
    detail: finding.detail,
    id: `doctor:${finding.key}`,
    title: finding.title,
    tone: finding.severity,
  }));
}

/** One finding: what is wrong, the evidence, and the fix when there is a safe one. */
function Finding({ finding }: { finding: DoctorFinding }): React.ReactNode {
  const fix = useFixDoctor();
  const dismiss = useDismiss();
  const confirm = useConfirm();
  const toast = useToast();
  const offer = finding.fix;

  async function applyFix(): Promise<void> {
    if (offer === null) return;
    const ok = await confirm({ body: <p>{offer.confirm}</p>, confirmLabel: offer.label, title: `${offer.label}?` });
    if (!ok) return;
    fix.mutate(finding.key, {
      onError: (error) => toast({ body: error.message, title: 'The fix was not made', tone: 'danger' }),
      onSuccess: (result) =>
        toast(
          result.job === null
            ? { body: `Changed ${result.changed.join(', ') || 'nothing'}.`, title: 'Fixed', tone: 'ok' }
            : { body: 'Follow it on the Activity page.', title: 'The fix is running', tone: 'ok' },
        ),
    });
  }

  return (
    <article aria-label={finding.title} className={`${styles['issue']} ${styles[ISSUE_CLASS[finding.severity]]}`}>
      <header className={styles['head']}>
        <span className={`${styles['badge']} ${styles[`${ISSUE_CLASS[finding.severity]}Badge`]}`}>
          {SEVERITY[finding.severity]}
        </span>
      </header>
      <h3 className={styles['flush']}>{finding.title}</h3>
      <p>{finding.detail}</p>
      {finding.evidence.length === 0 ? null : (
        <div>
          <h4 className={styles['label']}>What was found</h4>
          <ul className={styles['files']}>
            {finding.evidence.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      )}
      <footer className={styles['actions']}>
        {offer === null ? null : (
          <button className="small primary" disabled={fix.isPending} onClick={() => void applyFix()} type="button">
            <Wrench aria-hidden="true" size={14} /> {offer.label}
          </button>
        )}
        <span className="spacer" />
        <button
          className="small ghost"
          disabled={dismiss.isPending}
          onClick={() => dismiss.mutate({ dismiss: true, key: finding.key, label: finding.title })}
          title="Hide it. It comes back if what was found changes."
          type="button"
        >
          Dismiss
        </button>
      </footer>
    </article>
  );
}

function Dismissed({ items }: { items: DoctorFinding[] }): React.ReactNode {
  const dismiss = useDismiss();
  return (
    <details className={styles['dismissed']}>
      <summary>
        {items.length} dismissed finding{items.length === 1 ? '' : 's'}
      </summary>
      <ul className={styles['dismissedList']}>
        {items.map((finding) => (
          <li key={finding.key}>
            <span className={styles['dismissedText']}>
              <strong>{finding.title}</strong>
            </span>
            <button
              className="small ghost"
              disabled={dismiss.isPending}
              onClick={() => dismiss.mutate({ dismiss: false, key: finding.key, label: finding.title })}
              type="button"
            >
              <RotateCcw aria-hidden="true" size={14} /> Show again
            </button>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The Doctor: checks for problems that have broken real servers, each with what to do. */
export function DoctorCard(): React.ReactNode {
  const doctor = useDoctor();
  const refresh = useRefreshDoctor();
  const location = useLocation();
  const section = useRef<HTMLElement>(null);
  const loaded = doctor.data !== undefined;
  useEffect(() => {
    // Home links here by name; bring the card into view once it has something to show.
    if (loaded && location.hash === '#doctor') section.current?.scrollIntoView({ block: 'start' });
  }, [loaded, location.hash]);

  const open = openFindings(doctor.data);
  const dismissed = (doctor.data?.findings ?? []).filter((finding) => finding.dismissed);
  const checking = doctor.isPending || refresh.isPending;
  return (
    <section aria-labelledby="doctor-title" className="card stack-sm" id="doctor" ref={section}>
      <div className="row">
        <h2 className={styles['title']} id="doctor-title">
          <HeartPulse aria-hidden="true" size={18} /> Doctor
        </h2>
        <span className="spacer" />
        <button className="small ghost" disabled={checking} onClick={() => refresh.mutate()} type="button">
          <RefreshCw aria-hidden="true" className={checking ? 'spin' : ''} size={14} /> Check again
        </button>
      </div>
      {doctor.data === undefined ? (
        <p className="muted small">
          {doctor.isError ? `The checks could not run: ${doctor.error.message}` : 'Checking the server…'}
        </p>
      ) : (
        <>
          <p className="muted small">
            {open.length === 0
              ? `Nothing found by ${doctor.data.checks.length} checks`
              : `${open.length} problem${open.length === 1 ? '' : 's'} found by ${doctor.data.checks.length} checks`}
            , checked {formatRelative(doctor.data.checked_at)}. They also run every 15 minutes, and send an alert when
            alerts are on.
          </p>
          <div className={styles['issues']}>
            {open.map((finding) => (
              <Finding finding={finding} key={finding.key} />
            ))}
          </div>
          {doctor.data.errors.map((error) => (
            <p className="note warn small" key={error}>
              A check could not run: {error}
            </p>
          ))}
          {dismissed.length === 0 ? null : <Dismissed items={dismissed} />}
          <details className={styles['dismissed']}>
            <summary>What is checked</summary>
            <ul className="small">
              {doctor.data.checks.map((check) => (
                <li key={check.id}>{check.title}</li>
              ))}
            </ul>
          </details>
        </>
      )}
    </section>
  );
}
