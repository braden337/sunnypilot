<script lang="ts">
  import { untrack } from 'svelte';
  import { beforeNavigate } from '$app/navigation';
  import { archive, saveSettings } from '$lib/archive';
  import type { Settings, Tile } from '$lib/archive';
  let draft=$state<Settings|null>(null), saved=$state(''), message=$state(''), busy=$state(false), drag=$state<number|null>(null), target=$state<number|null>(null);
  const names:Record<Tile,string>={ecamera:'Wide camera',fcamera:'Forward camera',dcamera:'Driver camera',telemetry:'Telemetry'};
  const positions=['Top left','Top right','Bottom left','Bottom right'];
  const fields=[['speed','Speed'],['clock','Local date and time'],['street','Street and heading'],['logo','Comma logo'],['audio','Recorded audio']] as const;
  function subset(settings:Settings){return JSON.stringify({layout:settings.layout,grid_order:settings.grid_order,...Object.fromEntries(fields.map(([k])=>[k,settings[k]]))})}
  $effect(()=>{const incoming=$archive?.settings;if(incoming)untrack(()=>{if(!draft || (subset(draft)===saved && subset(incoming)!==saved)){draft=structuredClone(incoming);saved=subset(incoming)}})});
  const dirty=$derived(!!draft && subset(draft)!==saved);
  beforeNavigate(navigation=>{if(dirty&&!confirm('Discard unsaved settings?'))navigation.cancel()});
  function swap(from:number,to:number){if(!draft||from===to||from<0||to<0)return;const order=[...draft.grid_order];[order[from],order[to]]=[order[to],order[from]];draft.grid_order=order}
  function dropAt(event:PointerEvent){return Number(document.elementFromPoint(event.clientX,event.clientY)?.closest<HTMLElement>('[data-index]')?.dataset.index ?? -1)}
  async function save(){if(!draft)return;busy=true;message='';const submitted=subset(draft);try{await saveSettings({layout:draft.layout,grid_order:[...draft.grid_order],...Object.fromEntries(fields.map(([key])=>[key,draft![key]]))});saved=submitted;message='Video settings saved.'}catch(e){message=String(e)}finally{busy=false}}
</script>
{#snippet telemetry()}
  {#if draft}<div class="telemetry">{#if draft.street}<span class="street">HENDERSON HIGHWAY<br>NORTHBOUND</span>{/if}{#if draft.speed}<span class="speed">72<small>KM/H</small></span>{/if}{#if draft.clock}<span class="clock">18:42:07<br>2026-12-16</span>{/if}{#if draft.logo}<img src="/comma-mark.png" alt="comma mark">{/if}</div>{/if}
{/snippet}
<div class="heading"><h1>Video settings</h1><p class="muted">Choose cameras and telemetry for future private uploads.</p></div>
{#if draft}
<div class="split">
  <section class="panel"><h2>Layout preview</h2>
    <div class="video-preview" class:single={draft.layout!=='grid'}>
      {#if draft.layout==='grid'}{#each draft.grid_order as tile,index (tile)}
        <div class="tile draggable" data-tile={tile} data-index={index} class:dragging={drag===index} class:dragtarget={target===index} role="presentation" onpointerdown={e=>{drag=index;e.currentTarget.setPointerCapture(e.pointerId)}} onpointermove={e=>{if(drag!==null)target=dropAt(e)}} onpointerup={e=>{if(drag!==null)swap(drag,dropAt(e));drag=null;target=null}} onpointercancel={()=>{drag=null;target=null}}>
          {#if tile==='telemetry'}{@render telemetry()}{:else}<span>{names[tile]}</span>{/if}
        </div>
      {/each}{:else}<div class="tile">{draft.layout==='front'?'Forward camera':'Wide camera'}</div>{@render telemetry()}{/if}
    </div>
    <p class="hint">{draft.layout==='grid'?'Drag quadrants to swap cameras and telemetry.':'Example telemetry on a single camera.'}</p>
    {#if draft.layout==='grid'}<div class="grid-select">{#each positions as position,i}<label>{position}<select value={draft.grid_order[i]} onchange={e=>swap(i,draft!.grid_order.indexOf(e.currentTarget.value as Tile))}>{#each Object.entries(names) as [tile,name]}<option value={tile}>{name}</option>{/each}</select></label>{/each}</div>{/if}
  </section>
  <section class="panel"><h2>Composition</h2><label class="field">Video layout<select bind:value={draft.layout}><option value="front">Forward camera with overlays</option><option value="wide">Wide camera with overlays</option><option value="grid">Three cameras and telemetry panel</option></select></label>
    <div class="divider"><h3>Include in video</h3><div class="checks">{#each fields as [key,name]}<label><input type="checkbox" bind:checked={draft[key]}>{name}</label>{/each}</div></div>
    <div class="divider actions"><button class="primary" disabled={!dirty||busy} onclick={save}>Save video settings</button><span class="hint">{message||(dirty?'Unsaved changes':'Saved defaults')}</span></div>
  </section>
</div>{:else}<p>Loading settings…</p>{/if}
