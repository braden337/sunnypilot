import { preference, readArchive } from './archive-db';

interface Point { lat: number; lon: number }
interface Fix extends Point { timestamp: number }
interface Place extends Point { name: string; radius: number; is_home?: boolean }
interface Location { name: string }
interface Leg {
  id: string;
  start_fix?: Point | null;
  end_fix?: Point | null;
  start_location?: Location | null;
  end_location?: Location | null;
  gps_fallback?: Fix[];
}
interface Trip { legs: Leg[]; chapter_destinations?: string[] }
interface CachedTrack { host: string; samples: Fix[]; complete?: boolean }
type Coordinates = [number, number];
interface Stop { label: string; kind: 'start' | 'stop' | 'end'; leg: number; point: Coordinates }

const point = ({ lat, lon }: Point): Coordinates => [lat, lon];
const radians = (degrees: number) => degrees * Math.PI / 180;

function distance(a: Point, b: Point) {
  const h = Math.sin(radians(b.lat - a.lat) / 2) ** 2
    + Math.cos(radians(a.lat)) * Math.cos(radians(b.lat)) * Math.sin(radians(b.lon - a.lon) / 2) ** 2;
  return 12_742_000 * Math.asin(Math.min(1, Math.sqrt(h)));
}

function sectionsFor(samples: Fix[], maxGap: number) {
  const unique = new Map(samples.map(fix => [fix.timestamp, fix]));
  const sections: Coordinates[][] = [];
  let previous: Fix | undefined;
  for (const fix of [...unique.values()].sort((a, b) => a.timestamp - b.timestamp)) {
    const elapsed = previous ? fix.timestamp - previous.timestamp : 0;
    if (!previous || elapsed <= 0 || elapsed > maxGap || distance(previous, fix) > elapsed * 0.055) {
      sections.push([]);
    }
    sections[sections.length - 1].push(point(fix));
    previous = fix;
  }
  return sections;
}

function stopLabel(places: Place[], fix: Point | null | undefined, area: Location | null | undefined, fallback: string) {
  const match = fix && places.map(place => ({ place, meters: distance(fix, place) }))
    .filter(({ place, meters }) => meters <= place.radius)
    .sort((a, b) => Number(Boolean(b.place.is_home)) - Number(Boolean(a.place.is_home)) || a.meters - b.meters)[0];
  return match ? (match.place.is_home ? 'Home' : match.place.name) : (area?.name ?? fallback);
}

export function cachedTripMap(id: string) {
  return readArchive(db => {
    const value = db.prepare('SELECT record FROM v13_trip_history WHERE trip_id = ?').get(id)?.record;
    if (typeof value !== 'string') return null;
    const trip: Trip = JSON.parse(value);
    const places = preference<Place[]>(db, 'places') ?? [];
    const host = preference<string>(db, 'catalog_host');
    const stops: Stop[] = [];
    const first = trip.legs[0];
    if (first?.start_fix) {
      stops.push({ label: stopLabel(places, first.start_fix, first.start_location, 'Start'),
        kind: 'start', leg: 0, point: point(first.start_fix) });
    }
    const legs = trip.legs.map((leg, index) => {
      const tracks = ['1s', 'archive'].map(kind => preference<CachedTrack>(db, `v13:gps:${kind}:${leg.id}`))
        .filter((track): track is CachedTrack => Boolean(track && track.host === host));
      const cached = tracks.flatMap(track => track.samples);
      const fallback = cached.length === 0 && Boolean(leg.gps_fallback?.length);
      const samples = fallback ? leg.gps_fallback! : cached;
      const name = trip.chapter_destinations?.[index] ?? stopLabel(places, leg.end_fix, leg.end_location, 'Unknown area');
      if (leg.end_fix) {
        stops.push({ label: name, kind: index === trip.legs.length - 1 ? 'end' : 'stop',
          leg: index + 1, point: point(leg.end_fix) });
      }
      return { id: leg.id, name, sections: sectionsFor(samples, fallback ? 12000 : 5000),
        unavailable: !samples.length || (!fallback && !tracks.some(track => track.complete !== false)),
        sample_seconds: fallback ? 5 : 1 };
    });
    return { legs, stops };
  });
}
