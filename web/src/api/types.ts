// Shapes returned by the saltbox-ui daemon (see saltbox_ui/daemon/routes.py).

export type Issue = {
  level: 'error' | 'warning';
  message: string;
  path: string;
};

export type JobStatus = 'failed' | 'interrupted' | 'pending' | 'running' | 'succeeded';

/** An announcement `sb update` showed: Markdown text, and the migration tag it asks for, if any. */
export type Announcement = {
  date: string;
  message: string;
  migration: string | null;
  repo: string;
  title: string;
};

/** What a running job is waiting to be told: whether to run the migrations `sb update` listed. */
export type JobQuestion = {
  kind: 'migrations';
  migrations: { date: string; repo: string; tag: string }[];
  text: string;
};

export type Job = {
  announcements?: Announcement[];
  command: string[];
  command_line: string;
  finished_at: string | null;
  id: string;
  kind: string;
  log_path: string | null;
  question?: JobQuestion | null;
  returncode: number | null;
  started_at: string | null;
  status: JobStatus;
  tags: string[];
};

export type JobsStatus = {
  busy: boolean;
  current: Job | null;
  lock: Record<string, unknown> | null;
};

export type JobsResponse = JobsStatus & { jobs: Job[] };

export type JobRequest = {
  extra_vars?: string[];
  kind: 'install' | 'update' | 'validate';
  no_cache?: boolean;
  skip_tags?: string[];
  tags?: string[];
  verbosity?: number;
};

export type Disk = {
  /** It did not answer: the figures are the last ones known, or zeros. */
  stalled?: boolean;
  free: number;
  path: string;
  paths?: string[];
  percent: number;
  total: number;
  used: number;
};

export type Mount = { source: string; target: string; type: string };

export type Unit = { active: string; description: string; sub: string; unit: string };

export type ContainerSummary = {
  available: boolean;
  running: number;
  stopped: string[];
  total: number;
  unhealthy: string[];
};

export type Service = Record<string, unknown> & { service: string };

export type Overview = {
  config_issues: Record<string, Issue[]>;
  containers: ContainerSummary;
  updates: UpdatesSummary;
  host: {
    disks: Disk[];
    mounts: Mount[];
    reboot_packages?: string[];
    reboot_required: boolean;
    units: Unit[];
    /** Seconds since the server booted. */
    uptime?: number | null;
  };
  install: { configs_present: boolean; installed: boolean; roles_with_facts: string[] };
  jobs: JobsStatus & { recent: Job[] };
  services: Service[];
  /** Findings from the Doctor's last check that are not dismissed. */
  doctor?: { open: number };
};

/** A change the Doctor can make; `confirm` says exactly what it does. */
export type DoctorFix = { confirm: string; id: string; job: boolean; label: string };

export type DoctorFinding = {
  check: string;
  detail: string;
  dismissed: boolean;
  evidence: string[];
  fix: DoctorFix | null;
  key: string;
  severity: 'danger' | 'info' | 'warn';
  title: string;
};

export type Doctor = {
  checked_at: number;
  checks: { id: string; title: string }[];
  /** Checks that could not run, each with why. */
  errors: string[];
  findings: DoctorFinding[];
};

export type DoctorFixResult = { changed: string[]; fixed: string; job: Job | null };

export type UpdateState = 'current' | 'unknown' | 'update';

export type ContainerState = {
  health: string | null;
  image: string;
  name: string;
  status: string;
  update: UpdateState;
  update_detail: string;
  /** The running image's version and, when an update is published, the new one's ('' if unknown). */
  version?: string;
  update_version?: string;
  urls: string[];
};

/** One drive as Scrutiny sees it; the two verdicts are the drive's own and Scrutiny's. */
/** One SMART attribute that fails, with Scrutiny's name for it and its reason. */
export type DriveAttribute = {
  critical: boolean;
  description: string;
  failed_scrutiny: boolean;
  failed_smart: boolean;
  failure_rate: number | null;
  id: string;
  name: string;
  reason: string;
  value: number | null;
};

export type Drive = {
  capacity: number;
  checked_at: string | null;
  /** Set once someone has dismissed this exact failure; a new failing attribute clears it. */
  dismissed?: boolean;
  failed_scrutiny: boolean;
  failed_smart: boolean;
  failing?: DriveAttribute[];
  healthy: boolean;
  /** Names what is wrong, for dismissing it; null for a healthy drive. */
  key?: string | null;
  id: string;
  kind: 'HDD' | 'NVMe' | 'SSD';
  label: string;
  model: string;
  name: string;
  power_on_hours: number | null;
  serial: string;
  temperature: number | null;
};

/** Drive health; `installed` is false when Scrutiny is not there to ask. */
export type DriveHealth = { drives: Drive[]; error: string; installed: boolean };

/** A known error message: what it means and what to do about it. */
export type LogRule = {
  fix: string[];
  id: string;
  meaning: string;
  /** `problem`: not working (shown on Home). `minor`: works less well. `notice`: harmless. */
  severity: 'minor' | 'notice' | 'problem';
  title: string;
};

/** One error that recurs in a container's log; `message` is its latest occurrence. */
/** One Sonarr or Radarr: its quality profiles and how many series or films use each. */
export type ProfileUse = {
  app: 'radarr' | 'sonarr';
  error?: string;
  /** Asked for in recyclarr.yml but not in the app yet. */
  missing?: string[];
  name: string;
  /** "series" or "films". */
  noun?: string;
  profiles?: { count: number; id: number; name: string; synced: boolean }[];
  total?: number;
};

export type RecyclarrUsage = { instances: ProfileUse[] };

/** This app's own version, how it was installed, and whether a newer one can be had. */
export type SelfStatus = {
  can_update: boolean;
  checked_at: number;
  detail: string;
  latest: { url: string; version: string } | null;
  mode: 'source' | 'wheel';
  source: { branch: string; commit: string; path: string; remote_commit: string } | null;
  update_available: boolean;
  version: string;
};

/** What Claude made of an error. It is an explanation to read, not something that was done. */
export type Explanation = {
  asked_at: number;
  cause: string;
  confidence: 'high' | 'low' | 'medium';
  /** The Saltbox docs pages Claude was given with the log. */
  docs?: { title: string; url: string }[];
  lines_sent: number;
  steps: string[];
  summary: string;
};

/** Whether Claude Code is installed and signed in on the server, for the Saltbox user. */
export type ExplainStatus = { installed: boolean; method: string; signed_in: boolean; user: string };

export type LogGroup = {
  /** A fix the daemon can make itself, when one is safe on this server. */
  action?: { detail: string; id: string; label: string } | null;
  count: number;
  dismissed?: boolean;
  explanation?: Explanation | null;
  /** Marked fixed (by the person, or by a fix this app made) and not seen since. */
  fixed?: boolean;
  /** When it was marked fixed, in seconds; null when it was not. */
  fixed_at?: number | null;
  key: string;
  last_seen: string;
  /** The latest occurrence, in seconds; null when the log line had no time. */
  last_seen_at?: number | null;
  message: string;
  more_subjects?: number;
  /** Not seen for a while (``quiet_after`` seconds): most likely dealt with. */
  quiet?: boolean;
  /** Marked fixed, and has happened again since. */
  returned?: boolean;
  rule: LogRule | null;
  /** What the occurrences were about (files), each once. */
  subjects?: string[];
};

export type LogProblems = {
  available: boolean;
  checked_at: number;
  cloud_storage?: boolean;
  containers: { app: AppRef | null; groups: LogGroup[]; name: string }[];
  /** Seconds without an occurrence after which an issue counts as quiet. */
  quiet_after?: number;
  scanned: number;
  window: string;
};

/** What uninstalling an app would remove, and what stands in the way. */
/** A place another app's settings name the app being removed; uninstalling takes it out. */
export type UninstallReference = { app: string; container: string; kind: string; what: string };

export type UninstallPlan = {
  blockers: string[];
  containers: string[];
  folders: string[];
  instances: string[];
  references?: UninstallReference[];
};

export type UninstallResult = {
  cleaned?: string[];
  deleted: string[];
  kept: string[];
  not_cleaned?: string[];
  removed: string[];
};

/** Enough of an app to name it and update it. */
export type AppRef = Pick<App, 'repo' | 'role' | 'title'> & { core?: boolean };

/** An app with a newer image for one or more of its containers. */
export type PendingUpdate = AppRef & { containers: string[]; core: boolean };

export type UpdatesSummary = {
  /** One entry per app to update; the daemon decides which app each container belongs to. */
  apps?: PendingUpdate[];
  checked_at: number | null;
  pending: string[];
  running: boolean;
  saltbox?: string[];
  /** Containers with a newer image that no Saltbox role is known for. */
  unknown?: string[];
};

/** A Saltbox checkout (saltbox, sandbox, saltbox_mod) compared with the branch it tracks. */
export type RepoStatus = {
  branch: string;
  /** The repository's default branch; "" when it could not be read. */
  default_branch?: string;
  /** What the checkout is ("Saltbox", "Sandbox (community apps)"). */
  title?: string;
  commit: string;
  detail: string;
  name: string;
  path: string;
  remote_commit: string;
  source: string;
  status: UpdateState;
};

export type UpdatesResponse = {
  checked_at: number | null;
  error: string;
  images: Record<string, { containers: string[]; detail: string; image: string; status: UpdateState }>;
  repos?: RepoStatus[];
  running: boolean;
};

export type App = {
  app_links: AppLink[];
  categories: string[];
  containers: ContainerState[];
  /** Runs as part of Saltbox itself (Traefik, Authelia) rather than being an app someone picked. */
  core?: boolean;
  default_instances: string[];
  update_available: boolean;
  urls: string[];
  docs_url: string;
  install_tag: string | null;
  installed: boolean;
  instances: string[];
  link: string;
  main_tags: string[];
  repo: 'saltbox' | 'sandbox';
  role: string;
  sb_tag: string | null;
  section: string;
  selector: string | null;
  summary: string;
  supports_instances: boolean;
  tags: string[];
  title: string;
  when: string[];
};

export type Field = {
  /** The comment lines above the setting in Saltbox's defaults, one per line. */
  help: string[];
  hidden: boolean;
  hidden_reason: string | null;
  jinja: boolean;
  line: number;
  name: string;
  raw: string;
  scope: string;
  section: string;
  subsection: string;
  suffix: string | null;
  type: string;
  value: unknown;
};

/** One upstream release an update brings, from the app's GitHub releases. Notes are plain text. */
export type ReleaseNote = {
  body: string;
  name: string;
  prerelease: boolean;
  published_at: string;
  /** This release's page on GitHub, or "" when GitHub's answer named some other page. */
  url: string;
  version: string;
};

/** What an app's waiting update brings, as far as its GitHub releases say. */
export type ReleaseNotes = {
  error: string;
  /** More releases lie between the two versions than are listed. */
  more: boolean;
  /** The app's GitHub project, or "" when none is known for it. */
  project: string;
  releases: ReleaseNote[];
  releases_url: string;
};

export type AppDetail = {
  app: Omit<App, 'containers' | 'installed' | 'instances' | 'update_available' | 'urls'>;
  containers: ContainerState[];
  core?: boolean;
  installed: boolean;
  update_available: boolean;
  urls: string[];
  facts: Record<string, Record<string, string>>;
  fields: Field[];
  instances: string[];
  overrides: Record<string, Record<string, unknown>>;
};

export type ConfigFileSummary = {
  exists: boolean;
  filename: string;
  name: string;
  optional: boolean;
  schema: boolean;
  source: 'default' | 'file' | 'missing';
};

export type ConfigFile = {
  data: Record<string, unknown>;
  /** How many secrets the text shows as placeholders. */
  hidden?: number;
  issues: Issue[];
  name: string;
  path: string;
  source: 'default' | 'file' | 'missing';
  text: string;
};

export type Inventory = {
  data: Record<string, unknown>;
  hidden?: number;
  issues: Issue[];
  path: string;
  text: string;
};

export type Meta = {
  /** Identifies the web app the daemon is serving; a page built from another one should reload. */
  build?: string | null;
  domain?: string | null;
  layout: Record<string, string>;
  saltbox: { branch: string | null; commit: string | null; remote: string | null };
  user?: string | null;
  version: string;
  web: boolean;
};

export type StreamMessage = { text: string; type: 'log' } | { job: Job; type: 'done' };

export type ContainerAction = 'restart' | 'start' | 'stop';

export type ContainerLogs = { lines: string[]; name: string };

export type SetupStatus = 'done' | 'error' | 'manual' | 'skip' | 'todo';

export type SetupTask = { app: string; detail: string; id: string; status: SetupStatus; title: string };

export type SetupResponse = { summary: Partial<Record<SetupStatus, number>>; tasks: SetupTask[] };

export type FourKFilm = {
  /** The film's copy in the 4K Radarr; `ours` when this app added it (only those are removed). */
  copy: { has_file: boolean; ours: boolean; size: number } | null;
  marked: boolean;
  title: string;
  tmdb_id: number;
  year: number | null;
};

export type FourKFilms = {
  films: FourKFilm[];
  /** Films whose 4K copy a scheduled sync is holding back from removing, until confirmed. */
  held: number[];
  /** How many films are marked, over the whole library (null for a search). */
  marked: number | null;
  /** Matching films beyond the ones listed. */
  more: number;
  /** The 4K Radarr's quality profile new copies get. */
  profile: string | null;
};

/** A film in the 1080p Radarr whose file is 4K; `blocked` says why it can't be moved yet. */
export type FoundFilm = {
  blocked: string;
  /** Who measured the picture: Plex, Radarr, or "" when only the file's label says 4K. */
  measured_by?: '' | 'plex' | 'radarr';
  /** The measured picture size ("3840x1600"); "" when nobody measured the file. */
  resolution?: string;
  /** The 1080p profile it is put on after its 4K file has gone, when its own accepts 4K. */
  profile_to: string;
  quality: string;
  size: number;
  title: string;
  tmdb_id: number;
  year: number | null;
};

/** A run of moves to Radarr 4K: Radarr moves one film at a time. */
export type MoveProgress = {
  /** At the speed of the moves finished so far; null before the first. */
  bytes_per_second: number | null;
  current: { size: number; started: number | null; title: string } | null;
  done: number;
  seconds_left: number | null;
  total: number;
  waiting: number;
};

export type FourKFound = {
  failed: string[];
  progress?: MoveProgress | null;
  films: FoundFilm[];
  moving: number;
  /** Films Radarr hasn't measured: a 4K one named without "2160p" can't be told from 1080p. */
  unmeasured?: number;
};

export type FourKMoveResult = { skipped: { title: string; why: string }[]; started: string[] };

export type FourKSyncResult = { added: string[]; errors: string[]; held: string[]; removed: string[] };

/** The 4K library: a second Radarr (`radarr4k`) and whether it is connected. */
export type FourK = {
  /** Connect apps' steps for the 4K Radarr alone, once it runs. */
  connect: SetupResponse | null;
  folder: string;
  installed: boolean;
  instance: string;
  /** Whether radarr4k is in Saltbox's `radarr_instances`. */
  listed: boolean;
  /** Whether the first Radarr is installed. */
  radarr: boolean;
  running: boolean;
};

/** A physical drive and what it is for. */
export type PhysicalDisk = {
  /** What to type to agree to erasing it. */
  code: string;
  contents: string[];
  fingerprint: string;
  free_to_use: boolean;
  kind: 'HDD' | 'NVMe' | 'SSD';
  model: string;
  name: string;
  note: string;
  path: string;
  serial: string;
  size: number;
  state: 'blank' | 'data' | 'pool' | 'system' | 'used';
  usb: boolean;
};

export type DriveUse = 'fast' | 'pool';

/** An SSD mounted on its own, and which jobs it has; null when the app isn't there. */
export type FastDrive = {
  incomplete: boolean | null;
  model: string;
  mount: string;
  transcodes: boolean | null;
};

export type Drives = {
  disks: PhysicalDisk[];
  fast: FastDrive[];
  /** Where the mergerfs pool is, or null without one. */
  pool: string | null;
  /** Drives that can be replaced, and how much is on each. */
  replaceable: { mount: string; path: string; used: number }[];
  /** Where a drive added now would be mounted. */
  targets: Record<DriveUse, string | null>;
};

/** A drive being replaced: which, by what, and how far it is. */
export type DriveSwap = {
  /** Something is working on it now. */
  active: boolean;
  copied: number;
  error?: string;
  /** Files that could not be copied (the first 500), and how many there are. */
  missing?: string[];
  missing_count?: number;
  mount: string;
  new: SwapDrive;
  /** Apps that would not start again afterwards. */
  not_started?: string[];
  old: SwapDrive;
  phase: 'copied' | 'copying' | 'done' | 'finishing';
  speed?: number;
  total: number;
  unreadable?: string;
};

export type SwapDrive = Pick<PhysicalDisk, 'code' | 'kind' | 'model' | 'path' | 'serial' | 'size' | 'usb'>;

/** The anime library: a second Sonarr (`sonarranime`) and whether it is connected. */
export type Anime = {
  bazarr: boolean;
  /** Connect apps' steps for the anime Sonarr alone, once it runs. */
  connect: SetupResponse | null;
  /** Set up from here and not connected yet: the server does that by itself. */
  connecting: boolean;
  folder: string;
  installed: boolean;
  instance: string;
  /** Whether sonarranime is in Saltbox's `sonarr_instances`. */
  listed: boolean;
  recyclarr: boolean;
  running: boolean;
  /** Whether the first Sonarr is installed. */
  sonarr: boolean;
};

/** A show in the first Sonarr; `blocked` says why it can't be moved yet. */
export type AnimeShow = {
  blocked: string;
  /** Anime without a doubt: enough to be moved by itself when that is on. */
  certain: boolean;
  episodes: number;
  size: number;
  title: string;
  tvdb_id: number;
  /** What says it is anime ("genre Anime"); "" for one only a search found. */
  why: string;
  year: number | null;
};

export type AnimeShows = {
  auto: boolean;
  failed: string[];
  /** Shows in Sonarr Anime. */
  in_anime: number;
  /** Matching shows beyond the ones listed. */
  more: number;
  moving: number;
  /** The quality profile moved shows get. */
  profile: string | null;
  progress: MoveProgress | null;
  shows: AnimeShow[];
  /** Moves that need something first, and what. */
  waiting: string[];
};

export type AppLink = { name: string; purpose: string; url: string };

export type HostStats = {
  cores: number;
  /** How busy the CPUs were since the last reading (from /proc/stat), not the load average. */
  cpu_percent?: number | null;
  /** Of that time, the share spent waiting on disks and network mounts. */
  iowait_percent?: number | null;
  load: number[];
  load_percent: number | null;
  memory_percent: number | null;
  memory_total: number;
  memory_used: number;
  swap_total?: number;
  swap_used?: number;
  uptime: number | null;
};

/** qBittorrent's global seeding limits; `null` means that limit is off. */
export type SeedingLimits = {
  action: 'remove' | 'remove_files' | 'stop' | 'super_seed';
  days: number | null;
  inactive_days: number | null;
  ratio: number | null;
};

export type SeedingGroup = { count: number; size: number };

/** Finished torrents in qBittorrent: still seeding, or stopped and left there. */
export type SeedingStatus = {
  categories?: { name: string; seeding: number; stopped: number }[];
  error: string;
  installed: boolean;
  limits?: SeedingLimits;
  longest_seeding_days?: number;
  seeding?: SeedingGroup;
  stopped?: SeedingGroup;
  /** Apps in the catalogs that manage finished torrents by finer rules. */
  tools: (AppRef & { installed: boolean })[];
  /** No limit at all: nothing ever stops, so nothing is ever removed. */
  unlimited?: boolean;
};

export type ContainerStats = {
  cpu_percent: number;
  memory: number;
  memory_limit: number;
  memory_percent: number;
  name: string;
  pids: number;
};

export type Resources = { containers: ContainerStats[]; error: string; host: HostStats };

export type TailscaleStatus = {
  addresses?: string[];
  dns_name?: string;
  error?: string;
  hostname?: string;
  installed: boolean;
  magic_dns?: boolean;
  online?: boolean;
  owner?: string;
  peers?: number;
  peers_online?: number;
  running?: boolean;
  serve?: { enabled: boolean; error?: string; url?: string };
  state?: string;
  version?: string;
};

export type BackupSummary = {
  configured: boolean;
  destinations: { destination: string; enabled: boolean; kind: string }[];
  last_job: Job | null;
  latest: { age_seconds: number; modified: number; path: string; size: number } | null;
  schedule: string;
};

type Section<T> = ({ available: true } & T) | { available: false; error: string };

export type VpnStatus = {
  configured: boolean;
  container?: string;
  forwarded_port?: number | null;
  health?: string | null;
  public_ip?: string;
  qbittorrent_protected?: boolean;
  routed?: string[];
  running?: boolean;
};

export type DownloadItem = { eta?: number | null; name: string; progress: number; speed?: number; time_left?: string };

export type QbitStatus = { download_speed: number; downloading: number; items: DownloadItem[]; upload_speed: number };

export type SabStatus = {
  download_speed: number;
  downloading: number;
  items: DownloadItem[];
  paused: boolean;
  size_left: string;
  time_left: string;
};

export type PlexSession = {
  player: string;
  progress: number;
  state: string;
  subtitle: string;
  title: string;
  transcoding: boolean;
  type: string;
  user: string;
  /** Where the video is converted: `gpu`, `cpu`, or `''` when it is not converted. */
  hw?: '' | 'cpu' | 'gpu';
  hw_decode?: string;
  hw_encode?: string;
  /** Why Plex converts the stream, when it does, and what to try. */
  reason?: string;
  advice?: string;
};

export type UpcomingItem = {
  app: string;
  date: string;
  downloaded: boolean;
  kind: 'episode' | 'movie';
  subtitle: string;
  title: string;
};

export type MediaSnapshot = {
  checked_at: number;
  plex?: Section<{ sessions: PlexSession[] }>;
  qbittorrent?: Section<QbitStatus>;
  sabnzbd?: Section<SabStatus>;
  upcoming?: Section<{ errors: string[]; items: UpcomingItem[] }>;
  vpn?: Section<VpnStatus>;
};

export type RecyclarrProfile = { anime?: boolean; default: boolean; name: string; summary: string; trash_id: string };

export type RecyclarrApp = 'radarr' | 'sonarr';

export type RecyclarrStatus = {
  config_exists: boolean;
  installed: boolean;
  instances: Record<RecyclarrApp, string[]>;
  last_job: Job | null;
  managed: boolean;
  /** Installed instances the saved config leaves out (added since): saving brings them in. */
  missing?: Record<RecyclarrApp, string[]>;
  /** Which of the selected profiles each instance gets (a 4K instance gets the 2160p ones). */
  plan?: Record<RecyclarrApp, Record<string, string[]>>;
  profiles: Record<RecyclarrApp, RecyclarrProfile[]>;
  running: boolean;
  selected: Record<RecyclarrApp, string[]>;
};

export type AlertEvent = 'disk' | 'job_failed' | 'maintenance' | 'unhealthy' | 'updates' | 'vpn';

export type MaintenanceRun = {
  date: string;
  finished_at?: number;
  started_at: number;
  status?: 'failed' | 'nothing' | 'succeeded';
  steps: { detail?: string; job?: string; status: string; what: string }[];
};

export type AutomationSettings = {
  alerts: { enabled: boolean; events: Record<AlertEvent, boolean>; url: string };
  maintenance: { enabled: boolean; exclude: string[]; last_run?: MaintenanceRun; time: string };
};

export type AlertEntry = { at: number; body: string; event: AlertEvent; result?: string; sent: boolean; title: string };

export type AutomationStatus = {
  apprise_available: boolean;
  events: Record<AlertEvent, string>;
  history: AlertEntry[];
  next_maintenance: string | null;
  settings: AutomationSettings;
  url_from_accounts: boolean;
};

/** A film Radarr has as a disc image (.iso, .img). */
export type DiscImage = {
  file: string;
  file_id: number;
  movie_id: number;
  profile: string;
  /** False when its profile still allows DVD quality: a search could bring another image. */
  replaceable: boolean;
  size: number;
  title: string;
  year: number | null;
};

export type DiscImages = {
  instances: (
    { blocked_by_profile: string[]; films: DiscImage[]; name: string; size: number } | { error: string; name: string }
  )[];
};

export type DiscImagesResult = { deleted: number; searched: number; skipped: number };
