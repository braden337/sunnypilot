<script lang="ts">
  import { untrack } from 'svelte';
  import { archive, selected, tripCatalogFilters, duration, timeRange, label, tripState, matchesTripFilters } from '$lib/archive';
  const filtered = $derived($archive?.routes.filter(trip => matchesTripFilters(trip, $tripCatalogFilters)) ?? []);
  const filters = [['all','All'],['device','On device'],['history','Historical']];
  let catalogList = $state<HTMLUListElement>();
  let previousFilter = '';

  $effect(() => {
    if (catalogList) {
      untrack(() => {
        document.getElementById('catalog-' + $selected)?.scrollIntoView({ block: 'nearest' });
      });
    }
  });

  $effect(() => {
    const key = $tripCatalogFilters.availability + ':' + $tripCatalogFilters.search;
    if (previousFilter && key !== previousFilter && catalogList) catalogList.scrollTop = 0;
    previousFilter = key;
  });

  $effect(() => {
    if (filtered.length && !filtered.some(trip => trip.id === $selected)) {
      selected.set(filtered[0].id);
    }
  });

  function navigateCatalog(event: KeyboardEvent) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented || !filtered.length) return;
    const target = event.target instanceof HTMLElement ? event.target : null;
    const focusedRow = target?.closest('.trip-catalog-row');
    const control = target?.closest('input, textarea, select, button, a, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="combobox"]');
    // Keep keyboard shortcuts out of search, editing fields and unrelated controls.
    if (control && !focusedRow && !control.closest('.trip-filters')) return;

    if (event.key === 'Enter') {
      // Focused links and buttons already have their native Enter behavior.
      if (!control && $selected && filtered.some(trip => trip.id === $selected)) {
        event.preventDefault();
        document.getElementById('catalog-' + $selected)?.click();
      }
      return;
    }

    const direction = ['ArrowUp', 'ArrowLeft', 'k', 'h'].includes(event.key) ? -1
      : ['ArrowDown', 'ArrowRight', 'j', 'l'].includes(event.key) ? 1 : 0;
    if (!direction) return;
    event.preventDefault();
    const index = filtered.findIndex(trip => trip.id === $selected);
    const next = filtered[Math.max(0, Math.min(filtered.length - 1, index < 0 ? 0 : index + direction))];
    selected.set(next.id);
    const row = document.getElementById('catalog-' + next.id);
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: 'nearest' });
  }
</script>
<svelte:window onkeydown={navigateCatalog} />
<div class="heading trip-heading">
  <div class="row"><h1>Trips</h1>{#if $archive?.gps_cache?.total}<span class="badge" title="GPS tracks saved locally for offline trip maps">{$archive.gps_cache.scanning?'Caching GPS':'GPS cached'} · {$archive.gps_cache.cached}/{$archive.gps_cache.total} recordings</span>{/if}</div>
  <p class="muted">Browse and archive your recordings.</p>
</div>
{#if $archive}
  <div class="stats trip-stats">
    <div class="panel"><span class="muted">All trips</span><div class="stat">{$archive.routes.length}</div></div>
    <div class="panel"><span class="muted">On device</span><div class="stat">{$archive.routes.filter(t=>t.on_device!==false).length}</div></div>
    <div class="panel"><span class="muted">Archive pending</span><div class="stat">{$archive.auto_pending}</div></div>
  </div>
  {#if !$archive.home_configured}<div class="panel">Set a <a href="/places">saved Home location</a> to group your recordings.</div>{/if}
  <section class="panel trip-catalog">
    <div class="row"><h2>Trip catalog</h2><input class="search" type="search" placeholder="Search trips" aria-label="Search trips" bind:value={$tripCatalogFilters.search}></div>
    <div class="trip-filters" aria-label="Trip availability">
      {#each filters as [value,name]}<button class:active={$tripCatalogFilters.availability===value} aria-pressed={$tripCatalogFilters.availability===value} onclick={()=>tripCatalogFilters.update(filters=>({...filters,availability:value}))}>{name}</button>{/each}
    </div>
    <p class="hint trip-keyboard-help" id="trip-keyboard-help">Use arrow keys or H/J/K/L to move and Enter to open.</p>
    <div class="trip-catalog-header" aria-hidden="true"><span>Trip</span><span>Duration</span><span>Recordings</span><span>Status</span><span></span></div>
    <ul class="trip-catalog-list" aria-describedby="trip-keyboard-help" bind:this={catalogList}>
      {#each filtered as trip (trip.id)}
        <li>
          <a id={'catalog-'+trip.id} class="trip-catalog-row" class:keyboard-selected={trip.id===$selected}
             href={'/trips/'+encodeURIComponent(trip.id)} onfocus={()=>selected.set(trip.id)}>
            <div class="trip-catalog-name"><strong>{trip.display_title || trip.title}</strong><small>{timeRange(trip)}</small></div>
            <span class="trip-catalog-duration">{duration(trip.duration_seconds)}</span>
            <span class="trip-catalog-count">{trip.leg_count} {trip.leg_count===1?'leg':'legs'}<small>{trip.segment_count} segments</small></span>
            <span class="actions trip-catalog-status">{#if trip.on_device===false}<span class="badge">Historical</span>{/if}<span class="badge" data-state={tripState(trip,$archive)}>{label(tripState(trip,$archive))}</span></span>
            <span class="trip-catalog-arrow" aria-hidden="true">›</span>
          </a>
        </li>
      {:else}<li class="empty">No trips found.</li>{/each}
    </ul>
  </section>
{:else}<div class="panel">Loading archive…</div>{/if}
