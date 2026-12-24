<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { archive, connectionError, poll, request, activeStates } from '$lib/archive';
  import '../app.css';
  let { children } = $props();
  let refreshing = $state(false);
  const nav = [{href:'/trips',name:'Trips',icon:'▤'},{href:'/uploads',name:'Uploads',icon:'↑'},{href:'/places',name:'Saved places',icon:'⌖'},{href:'/video',name:'Video settings',icon:'▦'},{href:'/settings',name:'Archive settings',icon:'⚙'},{href:'/youtube',name:'YouTube',icon:'▷'}];
  const version = $derived($archive?.archive_version || 'v15');
  const running = $derived($archive?.uploads.find(job=>activeStates.has(job.state)));
  onMount(()=>{void poll();const timer=setInterval(poll,3000);return ()=>clearInterval(timer)});
  async function refresh(){refreshing=true;try{await request('/api/refresh',{});await poll()}catch(e){connectionError.set(String(e))}finally{refreshing=false}}
</script>
<svelte:head><title>Drive archive · {version}</title></svelte:head>
<div class="shell">
  <aside class="sidebar">
    <a class="brand" href="/trips"><span class="brand-mark">,</span><span>Drive archive<small>comma 3X · {version}</small></span></a>
    <nav aria-label="Main navigation">
      {#each nav as item}<a href={item.href} class:current={page.url.pathname===item.href || (item.href==='/trips' && (page.url.pathname==='/' || page.url.pathname.startsWith('/trips/')))} aria-current={page.url.pathname===item.href || (item.href==='/trips' && (page.url.pathname==='/' || page.url.pathname.startsWith('/trips/')))?'page':undefined}><span class="nav-icon" aria-hidden="true">{item.icon}</span>{item.name}</a>{/each}
    </nav>
    <div class="sidebar-bottom"><span class="dot" class:online={$archive?.status==='connected'}></span> {$archive?.status==='connected'?'Device connected':$archive?.status==='unavailable'?'Device unavailable':'Connecting…'}<small>{$archive?.youtube.connected?'YouTube connected':'YouTube disconnected'}</small></div>
  </aside>
  <main>
    <header class="topbar"><div><span class="muted">Personal archive</span>{#if running}<a class="live" href="/uploads"><span class="dot online"></span>{running.state === 'waiting'?'Waiting to retry':'Upload active'}</a>{/if}</div><button onclick={refresh} disabled={refreshing || $archive?.refreshing}>{refreshing || $archive?.refreshing?'Discovering…':'Refresh drives'}</button></header>
    {#if $connectionError}<p class="notice error">{$connectionError}</p>{/if}
    {#if $archive?.error}<p class="notice">{$archive.error} · Showing cached catalog.</p>{/if}
    {#if $archive && !$archive.hardware_ready}<p class="notice">Qualcomm hardware codec is unavailable. Check the device deployment.</p>{/if}
    <div class="content">{@render children()}</div>
  </main>
</div>
