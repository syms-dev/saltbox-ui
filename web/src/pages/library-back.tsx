import { ChevronLeft } from 'lucide-react';
import { Link } from 'react-router-dom';

/** The way back to the Library overview, above a section shown as its own page. */
export function BackToLibrary(): React.ReactNode {
  return (
    <Link className="button ghost small" to="/library">
      <ChevronLeft aria-hidden="true" size={16} /> Library
    </Link>
  );
}

/** A card's title: the page's own heading when the card is the page, else a section heading. */
export function CardTitle({
  children,
  className,
  id,
  page,
}: {
  children: React.ReactNode;
  className?: string | undefined;
  id: string;
  page: boolean;
}): React.ReactNode {
  const Tag = page ? 'h1' : 'h2';
  return (
    <Tag className={className} id={id}>
      {children}
    </Tag>
  );
}
