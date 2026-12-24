<script lang="ts">
  import { onMount } from 'svelte';
  import { archive, poll, request } from '$lib/archive';
  import type { Place } from '$lib/archive';
  import type { Map, LayerGroup, Circle } from 'leaflet';
  import 'leaflet/dist/leaflet.css';
  let node:HTMLDivElement, map:Map, layer:LayerGroup, circle:Circle|undefined;
  let leaflet: typeof import('leaflet')|undefined=$state();
  let editing=$state(''),name=$state(''),lat=$state(''),lon=$state(''),radius=$state(100),home=$state(false),message=$state(''),busy=$state(false);
  let fitted=false;
  onMount(()=>{let alive=true;import('leaflet').then(L=>{if(!alive)return;map=L.map(node).setView([49.9,-97.14],11);L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'}).addTo(map);layer=L.layerGroup().addTo(map);map.on('click',e=>choose(e.latlng.lat,e.latlng.lng));leaflet=L});return()=>{alive=false;map?.remove()}});
  function choose(a:number,b:number){lat=a.toFixed(6);lon=b.toFixed(6);map?.panTo([a,b])}
  function reset(){editing='';name='';lat='';lon='';radius=100;home=false}
  function edit(place:Place){editing=place.id;name=place.name;radius=place.radius;home=place.is_home;choose(place.lat,place.lon);if(map&&leaflet)map.fitBounds(leaflet.circle([place.lat,place.lon],{radius:place.radius}).getBounds(),{maxZoom:17,padding:[25,25]})}
  let mapSignature='';
  $effect(()=>{const L=leaflet;const snapshot=$archive;if(!L||!snapshot)return;const signature=JSON.stringify([snapshot.places,snapshot.home_candidates]);if(signature===mapSignature)return;mapSignature=signature;layer.clearLayers();
    const text=(value:string)=>{const span=document.createElement('span');span.textContent=value;return span};
    if(!fitted){const first=snapshot.places.find(p=>p.is_home)||snapshot.home_candidates[0];if(first){map.setView([first.lat,first.lon],13);fitted=true}}
    for(const p of snapshot.home_candidates){L.circleMarker([p.lat,p.lon],{radius:4,color:'#4b7860',fillOpacity:.75}).bindTooltip(text(p.label)).on('click',e=>{L.DomEvent.stopPropagation(e);choose(p.lat,p.lon)}).addTo(layer)}
    for(const p of snapshot.places){L.circle([p.lat,p.lon],{radius:p.radius,color:p.is_home?'#3866a5':'#c17a27',fillOpacity:.18}).bindTooltip(text(p.name+(p.is_home?' · Home':''))).on('click',e=>{L.DomEvent.stopPropagation(e);edit(p)}).addTo(layer)}
  });
  $effect(()=>{const L=leaflet,a=Number(lat),b=Number(lon),r=radius,h=home;if(!L)return;circle?.remove();if(lat&&lon&&Number.isFinite(a)&&Number.isFinite(b)&&Math.abs(a)<=90&&Math.abs(b)<=180&&r>=10&&r<=2000)circle=L.circle([a,b],{radius:r,color:h?'#3866a5':'#c17a27',fillOpacity:.22,dashArray:'6 4'}).addTo(map)});
  async function save(){busy=true;message='';try{await request('/api/places',{id:editing,name,lat,lon,radius:String(radius),is_home:home});reset();await poll();message='Saved place.'}catch(e){message=String(e)}finally{busy=false}}
  async function remove(place:Place){if(!confirm('Remove '+place.name+'?'))return;busy=true;try{await request('/api/places',{delete:place.id});if(editing===place.id)reset();await poll()}catch(e){message=String(e)}finally{busy=false}}
</script>
<div class="heading"><h1>Saved places</h1><p class="muted">Name frequently visited locations and set a radius for each. Mark a place as Home to define trip boundaries.</p></div>
<div class="split"><section class="panel"><h2>Location map</h2><div class="place-map" bind:this={node}></div><p class="hint">Click the map or a recorded endpoint to position a place.</p><label class="field">Recorded endpoint<select onchange={e=>{const p=$archive?.home_candidates[Number(e.currentTarget.value)];if(e.currentTarget.value!==''&&p)choose(p.lat,p.lon)}}><option value="">Choose recorded endpoint</option>{#each $archive?.home_candidates||[] as p,i}<option value={i}>{p.label}</option>{/each}</select></label></section>
<div class="stack"><section class="panel"><div class="row"><h2>{editing?'Edit saved place':'New place'}</h2><button onclick={reset}>New</button></div><label class="field">Place name<input maxlength="80" bind:value={name} placeholder="Apartment, Sun Wah, 88 Mart"></label><div class="two-fields"><label class="field">Latitude<input bind:value={lat} inputmode="decimal"></label><label class="field">Longitude<input bind:value={lon} inputmode="decimal"></label></div><label class="field">Radius (metres)<input type="number" min="10" max="2000" bind:value={radius}></label><label><input type="checkbox" bind:checked={home} onchange={()=>{if(!editing&&home&&radius===100)radius=250}}> This is my home</label><div class="divider"><button class="primary" disabled={busy||!name||!lat||!lon} onclick={save}>{editing?'Save changes':'Save place'}</button><p class="hint">{message}</p></div></section>
<section class="panel"><h2>Saved locations</h2>{#each $archive?.places||[] as p (p.id)}<div class="record row"><div><strong>{p.name}</strong><small>{p.radius} m {p.is_home?'· Home':''}</small></div><div class="actions"><button onclick={()=>edit(p)}>Edit</button><button class="danger" disabled={busy} onclick={()=>remove(p)}>Remove</button></div></div>{:else}<p class="hint">No saved places.</p>{/each}</section></div></div>
<p class="hint page-footer">Map data <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap contributors</a> · <a href="https://openfreemap.org/" target="_blank" rel="noreferrer">OpenFreeMap</a> © OpenMapTiles · City of Winnipeg neighborhood data.</p>
