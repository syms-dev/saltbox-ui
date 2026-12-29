import { useCheckUpdates, useJobs, useUpdates } from '../api/queries';
import { useJobActions } from '../lib/actions';
import type { RepoStatus } from '../api/types';
import { UpdateBadge } from './app-links';
import styles from './saltbox-updates.module.css';

/**
 * "Saltbox at abc1234", with the newer remote commit when there is one. The branch is
 * named only when it is not the repository's default (or the default is unknown).
 */
export function repoLine(repo: RepoStatus): string {
  const name = (repo.title ?? '') === '' ? repo.name : (repo.title ?? repo.name);
  const unusual = repo.branch !== '' && repo.branch !== (repo.default_branch ?? '');
  const remote = repo.status === 'update' && repo.remote_commit !== '' ? ` → ${repo.remote_commit}` : '';
  return `${name} at ${repo.commit}${unusual ? ` (branch ${repo.branch})` : ''}${remote}`;
}

/** Whether the Saltbox checkouts are behind their branches, and a button that runs `sb update`. `main`: it may be the page's filled button. */
export function SaltboxUpdates({ main = true }: { main?: boolean }): React.ReactNode {
  const updates = useUpdates();
  const jobs = useJobs();
  const check = useCheckUpdates();
  const actions = useJobActions();
  const repos = updates.data?.repos ?? [];
  const behind = repos.filter((repo) => repo.status === 'update');
  const busy = jobs.data?.busy ?? false;

  return (
    <section className="card">
      <div className="row">
        <h2 className={styles['title']}>Saltbox version</h2>
        <button
          disabled={check.isPending || updates.data?.running === true}
          onClick={() => check.mutate()}
          type="button"
        >
          Check now
        </button>
        <button
          className={main && behind.length > 0 ? 'primary' : ''}
          disabled={busy}
          onClick={() => void actions.updateSaltbox()}
          type="button"
        >
          Run <code>sb update</code>
        </button>
      </div>
      {repos.length === 0 ? (
        <p className="muted">{updates.data?.running === true ? 'Checking…' : 'Not checked yet.'}</p>
      ) : (
        <ul className={styles['repos']}>
          {repos.map((repo) => (
            <li key={repo.path}>
              <UpdateBadge detail={repo.detail} state={repo.status} /> <code>{repoLine(repo)}</code>
              {repo.status === 'unknown' && repo.detail !== '' ? (
                <div className={`muted ${styles['detail']}`}>{repo.detail}</div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
