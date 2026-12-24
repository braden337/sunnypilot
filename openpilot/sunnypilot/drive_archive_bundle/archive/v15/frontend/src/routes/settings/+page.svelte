<script lang="ts">
  import { untrack } from 'svelte';
  import { browser } from '$app/environment';
  import { beforeNavigate } from '$app/navigation';
  import { archive, selected, saveSettings, duration, poll, request } from '$lib/archive';
  import type { Settings } from '$lib/archive';
  let draft=$state<Settings|null>(null), saved=$state(''), message=$state(''), busy=$state(false);
  let clientFile = $state<File>();
  let importingClient = $state(false);
  let clientMessage = $state('');
  const localImport = browser && ['127.0.0.1', 'localhost'].includes(location.hostname);

  async function importDeviceClient(event: SubmitEvent) {
    event.preventDefault();
    if (!clientFile || importingClient) return;
    const form = event.currentTarget as HTMLFormElement;
    importingClient = true;
    clientMessage = '';
    try {
      if (clientFile.size > 8192) throw new Error('Choose a JSON file smaller than 8 KiB.');
      await request('/api/youtube/device-client', JSON.parse(await clientFile.text()));
      form.reset();
      clientFile = undefined;
      await poll();
      clientMessage = 'Client saved. Open Drive Archive → YouTube → Connect on the 3X to sign in.';
    } catch (error) {
      clientMessage = error instanceof SyntaxError ? 'The selected file is not valid JSON.' : String(error);
    } finally {
      importingClient = false;
    }
  }

  const fields=['join_radius','loop_title','description_template','auto_archive'] as const;
  function subset(settings:Settings){return JSON.stringify(Object.fromEntries(fields.map(key=>[key,settings[key]])))}
  $effect(()=>{const incoming=$archive?.settings;if(incoming)untrack(()=>{if(!draft || (subset(draft)===saved && subset(incoming)!==saved)){draft=structuredClone(incoming);saved=subset(incoming)}})});
  const dirty=$derived(!!draft&&subset(draft)!==saved);
  beforeNavigate(navigation=>{if(dirty&&!confirm('Discard unsaved settings?'))navigation.cancel()});
  const preview=$derived($archive?.routes.find(t=>t.id===$selected)||$archive?.routes[0]);
  const placeholders=['stops','legs','date','time','start','end','route','duration','distance','average_speed','max_speed','version','branch','commit','commit_date','model'];
  function description(){if(!draft||!preview)return 'Select a trip to preview.';const values:Record<string,string>={stops:preview.stops.join(' + ')||preview.title,legs:String(preview.leg_count),date:preview.start?.date||'Unknown',time:preview.start?.time||'Unknown',start:preview.start_location?.name||'Unknown',end:preview.end_location?.name||'Unknown',route:preview.number,duration:duration(preview.duration_seconds)};return draft.description_template.replace(/\{\{|\}\}|\{(\w+)\}/g,(match,key)=>key?values[key]||'[from recording]':match[0])}
  async function save(){if(!draft)return;busy=true;message='';const submitted=subset(draft);try{await saveSettings({join_radius:String(draft.join_radius),loop_title:draft.loop_title,description_template:draft.description_template,auto_archive:draft.auto_archive});saved=submitted;message='Archive settings saved.'}catch(e){message=String(e)}finally{busy=false}}
</script>
<div class="heading"><h1>Archive settings</h1><p class="muted">Control trip grouping, automatic archival and YouTube metadata.</p></div>
{#if draft}<div class="split"><div class="stack"><section class="panel"><h2>Automatic archive</h2><label><input type="checkbox" bind:checked={draft.auto_archive}> Automatically archive eligible trips</label><p class="hint">Privately upload closed eligible trips, oldest first, while the server is running. Turning off stops new automatic jobs.</p><p class="hint">{!$archive?.home_configured?'Set Home before enabling.':!$archive.youtube.connected?'Waiting for YouTube connection.':$archive.auto_pending?`${$archive.auto_pending} eligible trips · Next: ${$archive.auto_next}`:'All eligible trips are accounted for.'}</p></section>
<section class="panel"><h2>Trip grouping</h2><label class="field">Stop matching radius (m)<input type="number" min="10" max="2000" value={draft.join_radius} oninput={e=>{if(draft)draft.join_radius=e.currentTarget.value}}></label><label class="field">No-stop trip title<input maxlength="100" bind:value={draft.loop_title}></label><p class="hint">Home: {$archive?.home_name||'Not configured'} · <a href="/places">Manage saved places</a></p></section></div>
<section class="panel"><h2>YouTube metadata</h2><p class="hint">Titles use named stops joined with +. Cruises include selected areas. Recording date and chapters are generated from the recording.</p><label class="field">Description template<textarea rows="12" maxlength="4000" bind:value={draft.description_template}></textarea></label><p class="hint">{placeholders.map(p=>'{' + p + '}').join(' · ')}</p><div class="divider"><h3>Preview</h3><p><strong>{preview?.title || 'Select a trip'}</strong></p><div class="preview-text">{description()}</div></div></section></div>
<div class="panel row" style="margin-top:20px"><span class="hint">{message||(dirty?'Unsaved changes':'Saved defaults')}</span><button class="primary" disabled={!dirty||busy} onclick={save}>Save archive settings</button></div>
{:else}<p>Loading settings…</p>{/if}

{#if $archive?.archive_version === 'v15'}
  <section class="panel" style="margin-top:20px">
    <h2>YouTube QR sign-in</h2>
    <p class="hint">{$archive.device_client_configured ? 'Limited-input client configured.' : 'Import a Google OAuth client for TVs and Limited Input devices to enable Connect on the 3X.'}</p>
    {#if localImport}
      <form onsubmit={importDeviceClient}>
        <label class="field">Limited-input OAuth client JSON
          <input type="file" accept=".json,application/json" disabled={importingClient}
                 onchange={event => { clientFile = event.currentTarget.files?.[0]; clientMessage = ''; }}>
        </label>
        <button type="submit" class="primary" disabled={!clientFile || importingClient}>{importingClient ? 'Importing…' : 'Import OAuth client'}</button>
        <p class="hint" role="status">{clientMessage}</p>
      </form>
    {:else}
      <p class="hint">To import over an encrypted connection, run <code>ssh -N -L 8790:127.0.0.1:8790 comma@{browser ? location.hostname : 'COMMA_IP'}</code>
        and open <a href="http://127.0.0.1:8790/settings">Archive Settings through the tunnel</a>.</p>
    {/if}
  </section>
{/if}
