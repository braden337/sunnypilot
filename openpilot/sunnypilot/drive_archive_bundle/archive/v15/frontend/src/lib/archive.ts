import { writable, get } from 'svelte/store';

export interface Location { name: string; region?: string }
export interface Stamp { epoch: number; date: string; time: string; zone: string; label?: string }
export interface Leg { id: string; number: string; state: string; duration_seconds: number; start_location?: Location; end_location?: Location }
export interface Trip extends Leg { on_device?: boolean; title: string; display_title: string; start?: Stamp; end?: Stamp; closed: boolean; cruise_pending: boolean; leg_count: number; segment_count: number; video_bytes: number; missing_files: Record<string, number>; issues: string[]; clock_note?: string; legs: Leg[]; stops: string[] }
export type Tile = 'ecamera' | 'fcamera' | 'dcamera' | 'telemetry';
export interface Settings { layout: 'grid' | 'front' | 'wide'; grid_order: Tile[]; speed: boolean; clock: boolean; street: boolean; logo: boolean; audio: boolean; title_template: string; description_template: string; auto_archive: boolean; join_radius: string; loop_title: string }
export interface Channel { id: string; name: string }
export interface Job { id: string; route: string; title: string; state: string; channel: Channel; source?: { leg_ids: string[] }; automatic?: boolean; video_id?: string; message?: string; notes?: string[]; bytes_uploaded: number; completed_segments?: number; acknowledged_segments?: number; total_segments?: number; total_frames?: number; frames?: number; pause_requested?: boolean; completed?: string; created?: string }
export interface Place { id: string; name: string; lat: number; lon: number; radius: number; is_home: boolean }
export interface Candidate { lat: number; lon: number; label: string }
export interface Snapshot { archive_version?: string; device_client_configured?: boolean; gps_cache?: { cached: number; total: number; scanning: boolean }; routes: Trip[]; settings: Settings; uploads: Job[]; places: Place[]; home_candidates: Candidate[]; status: string; refreshing: boolean; updated?: string; error?: string; hardware_ready: boolean; home_configured: boolean; home_name?: string; leg_count: number; auto_pending: number; auto_next?: string; cruise_pending_count: number; reupload_available: boolean; youtube: { connected: boolean; configured: boolean; persistent: boolean; channel?: Channel; message?: string } }
export const archive = writable<Snapshot | null>(null);
export const connectionError = writable('');
export const selected = writable<string | null>(null);
export const activeStates = new Set(['queued','preflight','audio','rendering','uploading','recovering','waiting','finalizing']);
export async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, body === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed');
  return result;
}
let pending: Promise<void> | null = null;
export function poll() {
  if (pending) return pending;
  pending = (async () => {
    try {
      const snapshot = await request<Snapshot>('/api/archive');
      archive.set(snapshot);
      if (!snapshot.routes.some(route => route.id === get(selected))) selected.set(snapshot.routes[0]?.id ?? null);
      connectionError.set('');
    } catch (error) { connectionError.set(String(error)); }
    finally { pending = null; }
  })();
  return pending;
}
export async function saveSettings(changes: Partial<Settings>) {
  const current = get(archive);
  if (!current) throw new Error('Archive is unavailable');
  await request('/api/settings', {...current.settings,...changes});
  await poll();
}
export const duration = (seconds: number) => {const mins=Math.floor(seconds/60); return mins<1?Math.round(seconds)+' sec':[Math.floor(mins/60)?Math.floor(mins/60)+' hr':'',mins%60?mins%60+' min':''].filter(Boolean).join(' ');};
export const timeRange = (trip: Trip) => trip.start && trip.end ? `${trip.start.date} · ${trip.start.time.slice(0,5)}–${trip.end.date !== trip.start.date ? trip.end.date+' ':''}${trip.end.time.slice(0,5)} · ${trip.end.zone}` : 'Recording time unavailable';
export const driveName = (leg: Leg) => leg.start_location?.name === leg.end_location?.name ? leg.start_location?.name || 'Unknown area' : `${leg.start_location?.name || 'Unknown area'} → ${leg.end_location?.name || 'Unknown area'}`;
export const jobLink = (job: Job) => 'https://www.youtube.com/watch?v='+encodeURIComponent(job.video_id || '');
export const label = (state: string) => state.replaceAll('_',' ').replace(/^./, c=>c.toUpperCase());


export const tripCatalogFilters = writable({ search: '', availability: 'all' });
export function matchesTripFilters(trip: Trip, filters: { search: string; availability: string }) {
  return (filters.availability === 'all' || (filters.availability === 'device' ? trip.on_device !== false : trip.on_device === false)) &&
    [trip.title, trip.display_title, trip.number, trip.start?.date, ...trip.legs.map(leg => leg.number)]
      .join(' ').toLowerCase().includes(filters.search.toLowerCase());
}
export function tripState(trip: Trip, snapshot: Snapshot | null) {
  const job = snapshot?.uploads.slice().reverse().find(item => item.route === trip.id &&
    (trip.on_device === false || !snapshot.youtube.channel || item.channel.id === snapshot.youtube.channel.id));
  return job ? job.state : trip.on_device === false ? 'not uploaded' : trip.cruise_pending ? 'naming cruise' : trip.state;
}
