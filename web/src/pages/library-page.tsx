import { ChevronRight, Clapperboard, Disc3, MonitorPlay, SlidersHorizontal, Sprout } from 'lucide-react';
import { Link } from 'react-router-dom';

import {
  useAnime,
  useAnimeShows,
  useDiscImages,
  useFourK,
  useFourKFilms,
  useFourKFound,
  useRecyclarr,
  useSeeding,
} from '../api/queries';
import type {
  Anime,
  AnimeShows,
  DiscImages,
  FourK,
  FourKFilms,
  FourKFound,
  RecyclarrStatus,
  SeedingStatus,
} from '../api/types';
import { StatusDot } from '../components/status-dot';
import { formatRelative } from '../format';
import { AnimeCard, animeStep } from './anime-card';
import { DiscImagesCard } from './disc-images-card';
import { FourKCard, fourkStep } from './fourk-card';
import styles from './library-page.module.css';
import { RecyclarrCard } from './recyclarr-card';
import { SeedingCard } from './seeding-card';
import { PageHead } from './server-pages';

/** A section's state in a few words; `warn` when something wants doing. */
export type SectionStatus = { label: string; tone: 'muted' | 'ok' | 'warn' };

const READING: SectionStatus = { label: 'Reading…', tone: 'muted' };

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function fourkStatus(
  fourk: FourK | undefined,
  found: FourKFound | undefined,
  films: FourKFilms | undefined,
): SectionStatus {
  if (fourk === undefined) return READING;
  const step = fourkStep(fourk);
  if (step === 'radarr') return { label: 'Needs Radarr first', tone: 'muted' };
  if (step === 'install') return { label: 'Not set up', tone: 'muted' };
  if (step === 'starting') return { label: 'Radarr 4K is starting', tone: 'muted' };
  if (step === 'connect') return { label: 'Set up: connect Radarr 4K', tone: 'warn' };
  const toMove = (found?.films ?? []).filter((film) => film.blocked === '').length;
  if (toMove > 0) return { label: `${plural(toMove, '4K film')} to move out of Movies`, tone: 'warn' };
  if ((found?.moving ?? 0) > 0) return { label: `Moving ${plural(found?.moving ?? 0, 'film')}`, tone: 'muted' };
  return { label: films?.marked == null ? 'Ready' : `${plural(films.marked, 'film')} in 4K`, tone: 'ok' };
}

export function animeStatus(anime: Anime | undefined, shows: AnimeShows | undefined): SectionStatus {
  if (anime === undefined) return READING;
  const step = animeStep(anime);
  if (step === 'sonarr') return { label: 'Needs Sonarr first', tone: 'muted' };
  if (step === 'install') return { label: 'Not set up', tone: 'muted' };
  if (step === 'starting') return { label: 'Sonarr Anime is starting', tone: 'muted' };
  if (step === 'connect') {
    return anime.connecting
      ? { label: 'Sonarr Anime is being connected', tone: 'muted' }
      : { label: 'Set up: connect Sonarr Anime', tone: 'warn' };
  }
  if (shows === undefined) return { label: 'Ready', tone: 'ok' };
  if (shows.failed.length > 0) {
    return { label: `${plural(shows.failed.length, 'show')} could not be moved`, tone: 'warn' };
  }
  if (shows.waiting.length > 0) return { label: `${plural(shows.waiting.length, 'move')} waiting`, tone: 'warn' };
  if (shows.moving > 0) return { label: `Moving ${plural(shows.moving, 'show')}`, tone: 'muted' };
  const toMove = shows.shows.filter((show) => show.blocked === '').length;
  if (toMove > 0) return { label: `${plural(toMove, 'anime show')} still in TV Shows`, tone: 'warn' };
  return { label: `${plural(shows.in_anime, 'show')} in Anime`, tone: 'ok' };
}

export function profilesStatus(status: RecyclarrStatus | undefined): SectionStatus {
  if (status === undefined) return READING;
  if (!status.installed) return { label: 'Recyclarr is not installed', tone: 'muted' };
  if (!status.config_exists) return { label: 'Not set up', tone: 'warn' };
  const missing = [...(status.missing?.sonarr ?? []), ...(status.missing?.radarr ?? [])];
  if (missing.length > 0) return { label: `${missing.join(' and ')} not included yet`, tone: 'warn' };
  const saved = status.selected.sonarr.length + status.selected.radarr.length;
  const synced = status.last_job?.finished_at;
  return {
    label: `${plural(saved, 'profile')} saved${synced == null ? '' : `, synced ${formatRelative(synced)}`}`,
    tone: 'ok',
  };
}

export function seedingStatus(status: SeedingStatus | undefined): SectionStatus {
  if (status === undefined) return READING;
  if (!status.installed) return { label: 'qBittorrent is not installed', tone: 'muted' };
  if (status.error !== '') return { label: 'Could not read qBittorrent', tone: 'warn' };
  const seeding = status.seeding?.count ?? 0;
  if (status.unlimited === true) return { label: `No limit set; ${seeding} still seeding`, tone: 'warn' };
  return { label: `${seeding} still seeding`, tone: 'ok' };
}

export function discStatus(images: DiscImages | undefined): SectionStatus {
  if (images === undefined) return READING;
  if (images.instances.length === 0) return { label: 'Needs Radarr', tone: 'muted' };
  if (images.instances.some((instance) => 'error' in instance)) return { label: 'Could not read Radarr', tone: 'warn' };
  const count = images.instances.reduce((sum, instance) => sum + ('films' in instance ? instance.films.length : 0), 0);
  return count === 0
    ? { label: 'None found', tone: 'ok' }
    : { label: `${plural(count, 'film')} as disc images`, tone: 'warn' };
}

function Row({
  icon,
  status,
  summary,
  title,
  to,
}: {
  icon: React.ReactNode;
  status: SectionStatus;
  summary: string;
  title: string;
  to: string;
}): React.ReactNode {
  return (
    <li>
      <Link className={styles['row']} to={to}>
        <span aria-hidden="true" className={styles['icon']}>
          {icon}
        </span>
        <span className={styles['text']}>
          <strong>{title}</strong>
          <span className="small muted">{summary}</span>
          <StatusDot health={{ label: status.label, tone: status.tone }} />
        </span>
        <ChevronRight aria-hidden="true" className={styles['chevron']} size={20} />
      </Link>
    </li>
  );
}

/** What can be done to the library, one line each with how it stands; each opens its own page. */
export function LibraryPage(): React.ReactNode {
  const fourk = useFourK();
  const ready = fourk.data !== undefined && fourkStep(fourk.data) === 'ready';
  const found = useFourKFound(ready);
  const films = useFourKFilms('', ready);
  const anime = useAnime();
  const shows = useAnimeShows('', anime.data !== undefined && animeStep(anime.data) === 'ready');
  const recyclarr = useRecyclarr();
  const seeding = useSeeding();
  const discs = useDiscImages();
  return (
    <div className="stack">
      <PageHead title="Library">How your films and shows are fetched, kept and seeded.</PageHead>
      <ul aria-label="Library" className={styles['rows']}>
        <Row
          icon={<MonitorPlay size={22} />}
          status={fourkStatus(fourk.data, found.data, films.data)}
          summary="Everything in 1080p; 4K only for the films you choose"
          title="4K copies"
          to="/library/4k"
        />
        <Row
          icon={<Clapperboard size={22} />}
          status={animeStatus(anime.data, shows.data)}
          summary="Anime series in a library of their own, apart from TV Shows"
          title="Anime"
          to="/library/anime"
        />
        <Row
          icon={<SlidersHorizontal size={22} />}
          status={profilesStatus(recyclarr.data)}
          summary="The qualities Sonarr and Radarr look for (TRaSH Guides)"
          title="Quality profiles"
          to="/library/profiles"
        />
        <Row
          icon={<Sprout size={22} />}
          status={seedingStatus(seeding.data)}
          summary="When finished torrents stop seeding and get cleaned up"
          title="Seeding"
          to="/library/seeding"
        />
        <Row
          icon={<Disc3 size={22} />}
          status={discStatus(discs.data)}
          summary="Films that arrived as .iso files Plex can't play"
          title="Disc images"
          to="/library/disc-images"
        />
      </ul>
    </div>
  );
}

export function FourKPage(): React.ReactNode {
  return <FourKCard page />;
}

export function AnimePage(): React.ReactNode {
  return <AnimeCard page />;
}

export function ProfilesPage(): React.ReactNode {
  return <RecyclarrCard page />;
}

export function SeedingPage(): React.ReactNode {
  return <SeedingCard page />;
}

export function DiscImagesPage(): React.ReactNode {
  return <DiscImagesCard page />;
}
