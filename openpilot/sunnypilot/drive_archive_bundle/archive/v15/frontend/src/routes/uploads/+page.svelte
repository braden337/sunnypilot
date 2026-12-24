<script lang="ts">
  import { archive, activeStates, poll, request, label, jobLink } from '$lib/archive';
  import type { Job } from '$lib/archive';
  let message=$state(''), busy=$state(''), filter=$state('all');
  const jobs=$derived($archive?.uploads.slice().reverse()||[]);
  const running=$derived(jobs.filter(job=>activeStates.has(job.state)||['paused','expired'].includes(job.state)));
  const history=$derived(jobs.filter(job=>!running.includes(job) && (filter==='all'||job.state===filter)));
  function actions(job:Job){return !job.source?[]:activeStates.has(job.state)?['pause']:job.state==='paused'?['resume','cancel']:job.state==='expired'?['restart','cancel']:[];}
  async function act(job:Job, action:string){
    if(action==='restart'&&!confirm('Start a fresh YouTube upload? Review YouTube Studio first.'))return;
    if(action==='cancel'&&!confirm('Cancel and discard buffered progress?'))return;
    if(action==='forget'&&!confirm('Forget this local record and buffered progress? Automatic archival will turn off. Any uploaded video remains on YouTube.'))return;
    busy=job.id;message='';try{await request('/api/upload/action',{job:job.id,action});await poll();message=action==='forget'?'Local upload forgotten. Automatic archival is off.':''}catch(e){message=String(e)}finally{busy=''}
  }
</script>
{#snippet card(job:Job)}
  <article class="record">
    <div class="row"><strong>{job.title}</strong><span class="badge" data-state={job.state}>{label(job.state)}</span></div>
    <p class="hint">{job.automatic?'Automatic archive':'Manual upload'} · {job.source?.leg_ids?.join(' / ') || job.route}</p>
    {#if job.message}<p>{job.message}</p>{/if}
    {#if job.total_segments || job.total_frames}<progress max={job.total_segments || job.total_frames || 1} value={job.total_segments ? job.acknowledged_segments || 0 : job.frames || 0}></progress>{/if}
    <p class="hint">{((job.bytes_uploaded||0)/1048576).toFixed(1)} MiB acknowledged{#if job.total_segments} · {job.completed_segments||0}/{job.total_segments} encoded · {job.acknowledged_segments||0} acknowledged{/if}</p>
    {#if job.notes?.length}<p class="hint">{job.notes.join(' ')}</p>{/if}
    <div class="actions">{#each actions(job) as action}<button disabled={busy===job.id||(action==='pause'&&job.pause_requested)} onclick={()=>act(job,action)}>{label(action)}</button>{/each}
    {#if job.video_id}<a href={jobLink(job)} target="_blank" rel="noreferrer">View on YouTube ↗</a>{/if}
    <button class="danger" disabled={busy===job.id||(activeStates.has(job.state)&&!['queued','waiting'].includes(job.state))} onclick={()=>act(job,'forget')}>Forget local record</button></div>
  </article>
{/snippet}
<div class="heading"><h1>Uploads</h1><p class="muted">Monitor encoding, resumable transfers and previous uploads.</p></div>
{#if message}<p class="notice">{message}</p>{/if}
<div class="stack"><section class="panel"><div class="row"><h2>Current queue</h2><span class="badge">{running.length} {running.length===1?'job':'jobs'}</span></div>{#each running as job (job.id)}{@render card(job)}{:else}<p class="empty">No outstanding uploads.</p>{/each}</section>
<section class="panel"><div class="row"><h2>Upload history</h2><label class="field" style="margin:0">Filter<select bind:value={filter}><option value="all">All records</option><option value="uploaded">Uploaded</option><option value="failed">Failed</option><option value="canceled">Canceled</option></select></label></div>{#each history as job (job.id)}{@render card(job)}{:else}<p class="empty">No matching upload records.</p>{/each}</section></div>
