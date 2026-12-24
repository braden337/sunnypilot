<script lang="ts">
  import { archive, poll, request, activeStates } from '$lib/archive';
  let busy=$state(false), message=$state('');
  const running=$derived($archive?.uploads.some(j=>j.source&&activeStates.has(j.state)&&!['queued','waiting'].includes(j.state)));
  let clientFile = $state<File>();
  let importingClient = $state(false);
  let clientMessage = $state('');

  async function importDeviceClient(event: SubmitEvent) {
    event.preventDefault();
    if (!clientFile || importingClient) return;
    importingClient = true;
    clientMessage = '';
    try {
      if (clientFile.size > 8192) throw new Error('Choose a JSON file no larger than 8 KiB.');
      await request('/api/youtube/device-client', JSON.parse(await clientFile.text()));
      clientFile = undefined;
      clientMessage = 'Client saved. Open Archive → YouTube → Connect on the 3X.';
      await poll();
    } catch (error) {
      clientMessage = error instanceof SyntaxError ? 'The selected file is not valid JSON.' : String(error);
    } finally {
      importingClient = false;
    }
  }

  async function disconnect(){busy=true;message='';try{await request('/api/youtube/disconnect',{});await poll()}catch(e){message=String(e)}finally{busy=false}}
</script>
<div class="heading"><h1>YouTube</h1><p class="muted">Manage the channel used for your private drive archive.</p></div>
<section class="panel" style="max-width:780px">
  <div class="row"><h2>Account connection</h2><span class="badge">{$archive?.youtube.connected?'Connected':'Disconnected'}</span></div>
  {#if $archive?.youtube.connected}<h3>{$archive.youtube.channel?.name}</h3><p class="muted">{$archive.youtube.persistent?'Authorization saved on the comma':'Session authorization only'}</p><button disabled={busy||running} onclick={disconnect}>Disconnect</button>
  {:else if $archive?.device_client_status === 'ready'}
    <p>On the 3X, open <strong>Archive → YouTube → Connect</strong> and scan the sign-in QR code.</p>
  {/if}
  {#if $archive?.device_client_status === 'missing' || $archive?.device_client_status === 'invalid'}
    <h3>Set up QR sign-in</h3>
    {#if $archive.device_client_status === 'invalid'}
      <p>The current OAuth client is unusable. Import a new TVs and Limited Input devices client.</p>
    {:else}
      <p>Import a Google OAuth client for TVs and Limited Input devices to enable QR sign-in.</p>
    {/if}
    <p class="hint">Use a trusted local network. The archive page uses HTTP.</p>
    <form onsubmit={importDeviceClient}>
      <label class="field">Limited-input OAuth client JSON
        <input type="file" accept=".json,application/json" disabled={importingClient}
               onchange={event => { clientFile = event.currentTarget.files?.[0]; clientMessage = ''; }}>
      </label>
      <button type="submit" class="primary" disabled={!clientFile || importingClient}>{importingClient ? 'Importing…' : 'Import OAuth client'}</button>
    </form>
  {/if}
  <p class="hint" role="status">{clientMessage}</p>
  <p class="hint">{message||$archive?.youtube.message||''}</p>
  <div class="divider"><h3>Privacy and permissions</h3><p>Videos are uploaded privately. This local archive uses YouTube API Services to identify your channel and upload footage when you select a trip or enable automatic archival. Drive summaries, settings, saved places and upload history are stored on the comma 3X. The map loads online map tiles. Disconnect to remove locally saved authorization and request Google revocation.</p><div class="actions"><a href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer">YouTube Terms</a><a href="https://policies.google.com/privacy" target="_blank" rel="noreferrer">Google Privacy Policy</a><a href="https://myaccount.google.com/permissions" target="_blank" rel="noreferrer">Account permissions</a></div></div>
</section>
