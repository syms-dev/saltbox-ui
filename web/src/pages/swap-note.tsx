import { Link } from 'react-router-dom';

import { useDriveSwap } from '../api/queries';
import type { DriveSwap } from '../api/types';

/** Where replacing a drive stands, in a sentence. */
export function swapSummary(swap: DriveSwap): string {
  const percent = swap.total > 0 ? Math.min(99, Math.floor((swap.copied / swap.total) * 100)) : 0;
  if (swap.error !== undefined) return `Replacing ${swap.mount} has stopped and needs you.`;
  if (swap.phase === 'copying') return `Replacing ${swap.mount}: ${percent}% copied to ${swap.new.model}.`;
  if (swap.phase === 'copied') return `Replacing ${swap.mount}: the new drive is ready to change over.`;
  if (swap.phase === 'finishing') return `Replacing ${swap.mount}: changing over now.`;
  return `${swap.mount} is on its new drive. The old one can come out.`;
}

/** On Storage, while a drive is being replaced. */
export function SwapNote(): React.ReactNode {
  const swap = useDriveSwap().data?.swap ?? null;
  if (swap === null) return null;
  return (
    <div className={swap.error === undefined ? 'note row' : 'note warn row'}>
      <span>{swapSummary(swap)}</span>
      <span className="spacer" />
      <Link className="button" to="/storage/replace">
        See how it is going
      </Link>
    </div>
  );
}
