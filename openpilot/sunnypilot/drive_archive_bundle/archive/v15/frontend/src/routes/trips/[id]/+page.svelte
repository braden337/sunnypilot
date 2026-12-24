<script lang="ts">
  import { archive, selected, poll, request, activeStates, duration, timeRange, driveName, label, jobLink, tripState, tripCatalogFilters, matchesTripFilters } from '$lib/archive';
  import { page } from '$app/state';
  import { afterNavigate, goto } from '$app/navigation';
  import TripMap from '$lib/TripMap.svelte';
  let title=$state(''), busy=$state(false), message=$state('');
  let titleKey='';
  let enteredFromCatalog = false;
  let returning = false;
  afterNavigate(({ from, type }) => {
    const path = from?.url.pathname;
    enteredFromCatalog = type === 'link' && (path === '/' || path === '/trips' || path === '/trips/');
    returning = false;
  });
  const route=$derived($archive?.routes.find(t=>t.id===page.params.id));
  $effect(()=>{if(route)selected.set(route.id)});
  const jobs=$derived($archive?.uploads.filter(j=>j.route===route?.id && (route?.on_device===false || !$archive?.youtube.channel || j.channel.id===$archive.youtube.channel.id)) ?? []);
  const versions=$derived(jobs.filter(j=>j.state==='uploaded' && j.video_id));
  const again=$derived(versions.length>0 || jobs.some(j=>['interrupted','uncertain'].includes(j.state)));
  $effect(()=>{ const key=(route?.id || '')+'|'+(route?.title || ''); if(key!==titleKey){title=route?.title || '';message='';titleKey=key} });
  const reason=$derived.by(()=>{
    if (route?.on_device===false) return 'The original recording is no longer on the comma.';
    if (!$archive?.home_configured) return 'Set your home location first.';
    if (jobs.some(j=>j.source&&(activeStates.has(j.state)||['paused','expired'].includes(j.state)))) return 'An unfinished upload exists. Manage it on Uploads.';
    if ($archive.status!=='connected') return 'Connect the comma and refresh the catalog.';
    if (!$archive.hardware_ready) return 'Start '+($archive.archive_version||'v13')+' from regular macOS Terminal.';
    if (!route || route.cruise_pending || !route.closed || !['complete','incomplete'].includes(route.state) || route.duration_seconds<60 || route.duration_seconds>43200) return 'Select a closed eligible trip.';
    if (!$archive.youtube.connected) return 'Connect YouTube first.';
    if (again && !$archive.reupload_available) return 'Upload again is unavailable.';
    if (!title.trim() || title.length>100 || /[<>]/.test(title)) return 'Enter a valid title of up to 100 characters.';
    return '';
  });
  function handleEscape(event: KeyboardEvent) {
    if (event.key !== 'Escape' || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
        || event.defaultPrevented || event.repeat || returning) return;
    const target = event.target instanceof HTMLElement ? event.target : null;
    if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="combobox"], .trip-map')) return;
    event.preventDefault();
    returning = true;
    if (route) {
      selected.set(route.id);
      if (!matchesTripFilters(route, $tripCatalogFilters)) {
        tripCatalogFilters.set({ search: '', availability: 'all' });
      }
    }
    if (enteredFromCatalog) window.history.back();
    else void goto('/trips', { replaceState: true });
  }

  async function upload(){if(!route||reason)return;busy=true;message='';try{await request('/api/upload',{route:route.id,title:title.trim(),...(again?{new_upload:true}:{})});await poll();message='Upload queued. View progress on Uploads.'}catch(e){message=String(e)}finally{busy=false}}
</script>
<svelte:window onkeydown={handleEscape} />
<div class="trip-detail-page">
  <a class="back-link" href="/trips" title="Return to trip catalog (Escape)">← All trips</a>
  {#if route}
    <div class="heading">
      <div class="row"><h1>{route.display_title || route.title}</h1><span class="actions">{#if route.on_device===false}<span class="badge">Historical</span>{/if}<span class="badge" data-state={tripState(route,$archive)}>{label(tripState(route,$archive))}</span></span></div>
      <p class="muted">{timeRange(route)} · {duration(route.duration_seconds)}</p>
      {#if route.on_device===false}<p class="hint">Saved trip history · Original footage is no longer available on the device.</p>{/if}
    </div>
    <div class="stack">
      <section class="panel trip-detail-map">
        {#key route.id+":"+route.segment_count+":"+route.duration_seconds+":"+route.on_device}<TripMap tripId={route.id} historical={route.on_device===false}/>{/key}
      </section>
      <div class="split">
        <section class="panel"><h2>Recording details</h2>
          <dl><dt>Recording</dt><dd>{timeRange(route)}</dd><dt>Duration</dt><dd>{duration(route.duration_seconds)}</dd><dt>Trip ID</dt><dd>{route.id}</dd><dt>Footage</dt><dd>{(route.video_bytes/1024**3).toFixed(2)} GiB</dd><dt>Audio files</dt><dd>{route.segment_count-(route.missing_files['qcamera.ts']||0)} / {route.segment_count}</dd></dl>
        {#if route.issues.length || route.clock_note}<p class="hint">{route.issues.join(' · ')} {route.clock_note || ''}</p>{/if}
        </section>
        <section class="panel"><h3>Recording legs</h3>{#each route.legs as leg}<div class="record"><strong>{driveName(leg)}</strong><p class="hint">{leg.number} · {duration(leg.duration_seconds)} · {label(leg.state)}</p></div>{/each}</section>
      </div>
      {#if route.on_device!==false}<section class="panel"><h2>Private YouTube upload</h2><label class="field">Video title<input maxlength="100" bind:value={title}></label><p class="hint">Private · Not made for kids · Using saved <a href="/video">video settings</a></p><p class="hint">By uploading you certify that the content complies with <a href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer">YouTube Terms of Service</a> and applicable copyright and privacy rights.</p>
          {#if again}<p class="hint">Creates a separate private video. Review any unconfirmed previous upload in YouTube Studio.</p>{/if}
          <button class="primary" disabled={!!reason||busy} onclick={upload}>{again?'Upload again':'Upload selected trip'}</button><p class="hint">{reason || message}</p>
        </section>{/if}
      {#if versions.length}<section class="panel"><h2>Uploaded versions</h2>{#each versions as job}<div class="record"><a href={jobLink(job)} target="_blank" rel="noreferrer">{job.title}</a><small>{job.completed || job.created || ''}</small></div>{/each}</section>{/if}
    </div>
  {:else if $archive}
    <div class="panel"><h2>Trip unavailable</h2><p>This trip is no longer in the catalog.</p><a href="/trips">Return to all trips</a></div>
  {:else}
    <div class="panel">Loading trip…</div>
  {/if}
</div>
