<script lang="ts">
  import { onMount, tick } from 'svelte';
  import type { Map, LayerGroup, LatLngTuple } from 'leaflet';
  import 'leaflet/dist/leaflet.css';

  interface Track { id: string; name: string; sections: LatLngTuple[][]; unavailable: boolean; sample_seconds: number }
  interface Stop { label: string; kind: 'start'|'stop'|'end'; leg: number; point: LatLngTuple }
  interface TripMapData { legs: Track[]; stops: Stop[] }
  let { tripId, historical = false }: { tripId: string; historical?: boolean } = $props();
  let container: HTMLDivElement;
  let map: Map | undefined;
  let layer: LayerGroup | undefined;
  let data = $state<TripMapData | null>(null);
  let message = $state('Reading recorded GPS…');
  let loading = $state(true);
  const colors = ['#27825f', '#366cbb', '#bb632d', '#8c59ba', '#b78c20', '#14868a', '#b34d71'];
  const color = (index: number) => colors[index % colors.length];
  const stopText = (stop: Stop) => stop.kind === 'start' ? 'Start' : stop.kind === 'end' ? 'Finish' : 'Stop ' + stop.leg;

  onMount(() => {
    const abort = new AbortController();
    let observer: ResizeObserver | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const text = (value: string) => { const element = document.createElement('span'); element.textContent = value; return element; };

    async function load() {
      try {
        const response = await fetch('/api/trip-map/' + encodeURIComponent(tripId), { signal: abort.signal });
        const result = await response.json();
        if (response.status === 202) {
          if (!abort.signal.aborted) retry = setTimeout(() => { retry = undefined; void load(); }, 1500);
          return;
        }
        if (!response.ok) throw new Error(result.error || 'Could not read GPS path.');
        const L = await import('leaflet');
        if (abort.signal.aborted) return;
        data = result;
        if (!data) return;
        await tick();
        if (abort.signal.aborted) return;
        map = L.map(container, { scrollWheelZoom: false }).setView([49.9, -97.1], 10);
        layer = L.layerGroup().addTo(map);
        L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
          maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        }).addTo(map);
        const points: LatLngTuple[] = [];
        for (const [index, leg] of data.legs.entries()) {
          for (const section of leg.sections) {
            points.push(...section);
            if (section.length > 1) {
              L.polyline(section, { color: color(index), weight: 5, opacity: .9 })
                .bindTooltip(text('Leg ' + (index + 1) + ' · ' + leg.name)).addTo(layer);
            } else if (section.length === 1) {
              L.circleMarker(section[0], { color: color(index), radius: 3 }).addTo(layer);
            }
          }
        }
        const groups: Stop[][] = [];
        for (const stop of data.stops) {
          points.push(stop.point);
          const nearby = groups.find(group => map!.distance(group[0].point, stop.point) < 25);
          if (nearby) nearby.push(stop);
          else groups.push([stop]);
        }
        for (const group of groups) {
          const markerLabel = group.map(stop => stop.kind === 'start' ? 'S' : stop.kind === 'end' ? 'F' : String(stop.leg)).join('/');
          const icon = L.divIcon({ className: 'trip-stop-icon', html: '<span>' + markerLabel + '</span>', iconSize: [32, 32], iconAnchor: [16, 16] });
          L.marker(group[0].point, { icon }).bindTooltip(text(group.map(stop => stopText(stop) + ' · ' + stop.label).join(' / '))).addTo(layer);
        }
        if (points.length) map.fitBounds(L.latLngBounds(points), { padding: [24, 24], maxZoom: 16 });
        observer = new ResizeObserver(() => map?.invalidateSize());
        observer.observe(container);
        message = data.legs.some(leg => leg.unavailable) ?
          historical ? 'Some GPS tracks were never cached. Showing available recorded positions and stops.' : 'Some GPS tracks are unavailable. Connect the comma and reselect the trip to retry.' :
          points.length ? '' : 'No usable GPS positions were recorded.';
      } catch (error) {
        if (!abort.signal.aborted) message = String(error);
      } finally {
        if (!abort.signal.aborted && !retry) loading = false;
      }
    }
    // A selected trip can need a log scan; keep the rest of the UI responsive.
    void load();
    return () => { abort.abort(); clearTimeout(retry); observer?.disconnect(); map?.remove(); };
  });
</script>
<div class="trip-map-wrap">
  <div class="row"><h3>Recorded route</h3>{#if loading}<span class="hint">Loading GPS…</span>{/if}</div>
  <div class="trip-map" class:map-hidden={!data} bind:this={container} aria-label="Map of the selected trip"></div>
  {#if message}<p class="hint" role="status">{message}</p>{/if}
  {#if data}
    <div class="map-legend">
      {#each data.legs as leg, index}<span><i style:background={color(index)}></i> Leg {index + 1} · {leg.name}</span>{/each}
    </div>
    {#if data.stops.length}
      <ol class="map-stops">{#each data.stops as stop}<li><span class="map-stop-number">{stop.kind === 'start' ? 'S' : stop.kind === 'end' ? 'F' : stop.leg}</span><span><small>{stopText(stop)}</small>{stop.label}</span></li>{/each}</ol>
    {/if}
    <p class="hint">Recorded GPS samples{data.legs.some(leg=>leg.sample_seconds===5)?' (cached paths may be sampled every five seconds)':' (every second where available)'} · Gaps in the track indicate missing or discontinuous fixes.</p>
  {/if}
</div>
