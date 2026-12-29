import { useEffect, useState } from 'react';

type LoadingProps = { what?: string };

/** After this long, a page that is still loading says that it knows. */
const SLOW_AFTER_MS = 8_000;

export function Loading({ what = 'data' }: LoadingProps): React.ReactNode {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW_AFTER_MS);
    return () => clearTimeout(timer);
  }, []);
  return (
    <div aria-busy="true" className="muted" role="status">
      <p>Loading {what}…</p>
      {slow ? (
        <p className="small">This is taking longer than usual: something on the server is slow to answer.</p>
      ) : null}
    </div>
  );
}

type ErrorMessageProps = { error: unknown; prefix?: string };

export function ErrorMessage({ error, prefix }: ErrorMessageProps): React.ReactNode {
  const message = error instanceof Error ? error.message : String(error);
  return (
    <p role="alert" style={{ color: 'var(--color-danger)' }}>
      {prefix === undefined ? message : `${prefix}: ${message}`}
    </p>
  );
}
