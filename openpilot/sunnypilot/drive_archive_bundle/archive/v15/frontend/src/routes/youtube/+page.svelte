<script lang="ts">
  import { archive, poll, request, activeStates } from '$lib/archive';
  let busy=$state(false), message=$state('');
  const running=$derived($archive?.uploads.some(j=>j.source&&activeStates.has(j.state)&&!['queued','waiting'].includes(j.state)));
  async function connect(){busy=true;message='';try{const result=await request<{url:string}>('/api/youtube/connect',{});window.location.assign(result.url)}catch(e){message=String(e);busy=false}}
  async function disconnect(){busy=true;message='';try{await request('/api/youtube/disconnect',{});await poll()}catch(e){message=String(e)}finally{busy=false}}
</script>
<div class="heading"><h1>YouTube</h1><p class="muted">Manage the channel used for your private drive archive.</p></div>
<section class="panel" style="max-width:780px">
  <div class="row"><h2>Account connection</h2><span class="badge">{$archive?.youtube.connected?'Connected':'Disconnected'}</span></div>
  {#if $archive?.youtube.connected}<h3>{$archive.youtube.channel?.name}</h3><p class="muted">{$archive.youtube.persistent?'Authorization saved on the comma':'Session authorization only'}</p><button disabled={busy||running} onclick={disconnect}>Disconnect</button>
  {:else}<p>{$archive?.youtube.configured===false?'Desktop OAuth client JSON not found.':'Connect your channel to upload private videos. For first-time sign-in, open the archive through an SSH tunnel at http://127.0.0.1:8790/youtube.'}</p><button class="primary" disabled={busy||running||!$archive?.youtube.configured} onclick={connect}>Connect YouTube</button>{/if}
  <p class="hint">{message||$archive?.youtube.message||''}</p>
  <div class="divider"><h3>Privacy and permissions</h3><p>Videos are uploaded privately. This local archive uses YouTube API Services to identify your channel and upload footage when you select a trip or enable automatic archival. Drive summaries, settings, saved places and upload history are stored on the comma 3X. The map loads online map tiles. Disconnect to remove locally saved authorization and request Google revocation.</p><div class="actions"><a href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer">YouTube Terms</a><a href="https://policies.google.com/privacy" target="_blank" rel="noreferrer">Google Privacy Policy</a><a href="https://myaccount.google.com/permissions" target="_blank" rel="noreferrer">Account permissions</a></div></div>
</section>
