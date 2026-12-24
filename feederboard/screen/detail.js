/* Browser-local selection keyed by aircraft identity, independent of scene/page. */
'use strict';
window.FlightDetail=(()=>{
 let selectedId=null,reservedHeight=0;
 const panel=document.createElement('aside');panel.id='flight-detail';panel.hidden=true;panel.setAttribute('aria-label','Selected flight details');
 panel.innerHTML=`<button id="detail-close" type="button" aria-label="Close flight details">×</button>
 <div class="detail-identity"><div class="detail-brand"><img id="detail-logo" alt="" hidden><div><div id="detail-flight"></div><div id="detail-airline"></div></div></div><div class="detail-aircraft"><span id="detail-type"></span><span id="detail-registration"></span></div></div>
 <div class="detail-route"><div><div class="detail-route-label">From</div><div id="detail-origin-city" class="detail-city"></div><div id="detail-origin" class="detail-airport"></div></div><span class="detail-route-arrow" aria-hidden="true">→</span><div><div class="detail-route-label">To</div><div id="detail-destination-city" class="detail-city"></div><div id="detail-destination" class="detail-airport"></div></div></div>
 <dl class="detail-metrics"><div><dt>Altitude</dt><dd><span id="detail-altitude"></span><small>ft</small></dd></div><div><dt>Ground speed</dt><dd><span id="detail-speed"></span><small>kt</small></dd></div><div><dt>Distance</dt><dd><span id="detail-distance"></span><small>NM</small></dd></div><div><dt>Ground track</dt><dd><span id="detail-track"></span><small>°</small></dd></div><div><dt>Vertical rate</dt><dd><span id="detail-vertical"></span><small>ft/min</small></dd></div><div><dt>Bearing</dt><dd><span id="detail-bearing-arrow" aria-hidden="true">↑</span><span id="detail-bearing"></span></dd></div></dl>`;
 document.body.append(panel);
 const find=id=>document.getElementById('detail-'+id);
 const set=(id,value)=>{
   const field=find(id);
   field.textContent=value??'';
   field.hidden=!field.textContent;
   if(field.closest('dd'))field.closest('dd').parentElement.hidden=field.hidden;
 };
 const number=(value,digits=0)=>value==null?'':Number(value).toLocaleString('en-US',{minimumFractionDigits:digits,maximumFractionDigits:digits});
 function syncHeight(){
   const height=panel.hidden?0:Math.ceil(panel.getBoundingClientRect().height);
   if(height===reservedHeight)return false;
   reservedHeight=height;document.body.style.setProperty('--flight-detail-height',height+'px');return true;
 }
 new ResizeObserver(()=>{if(syncHeight())dispatchEvent(new Event('flight-detail-resize'));}).observe(panel);
 function select(hex){selectedId=hex;}
 function clear(){selectedId=null;panel.hidden=true;document.body.classList.remove('flight-selected');syncHeight();}
 function selected(){return selectedId;}
 function update(snapshot,stale=false,enabled=true){
   const flight=selectedId&&(snapshot?.flights?.find(f=>f.hex_id===selectedId)||snapshot?.detail_flights?.find(f=>f.hex_id===selectedId));
   if(stale||!flight){clear();return null;}
   panel.hidden=!enabled;document.body.classList.toggle('flight-selected',enabled);
   if(!enabled){syncHeight();return flight;}
   const color=`rgb(${flight.color.join(',')})`;panel.style.setProperty('--flight-color',color);
   set('flight',flight.flight);set('airline',flight.airline);
   const registration=flight.registration!==flight.flight?flight.registration:'';
   set('type',flight.aircraft_type);set('registration',registration);
   panel.querySelector('.detail-aircraft').hidden=!flight.aircraft_type&&!registration;
   let endpoints=0;
   for(const endpoint of ['origin','destination']){
     const city=flight[endpoint+'_city'],airport=flight[endpoint];
     set(endpoint+'-city',city||airport);
     set(endpoint,city&&airport!==city?airport:'');
     find(endpoint).parentElement.hidden=!city&&!airport;
     if(city||airport)endpoints++;
   }
   panel.querySelector('.detail-route').hidden=endpoints===0;
   panel.querySelector('.detail-route-arrow').hidden=endpoints<2;
   set('altitude',number(flight.altitude_ft));set('speed',number(flight.speed_kts));set('distance',number(flight.distance_nm,1));
   set('track',flight.track_deg==null?'':number(flight.track_deg%360));set('vertical',number(flight.vertical_rate_fpm));
   const bearing=flight.bearing_deg;
   set('bearing',bearing==null?'':Math.round(bearing%360)+'° '+['N','NE','E','SE','S','SW','W','NW'][Math.round(bearing/45)%8]);
   find('bearing-arrow').style.transform=`rotate(${bearing??0}deg)`;
   const logo=find('logo');
   if(flight.logo){if(logo.getAttribute('src')!==flight.logo){logo.hidden=false;logo.src=flight.logo;}}
   else{logo.hidden=true;logo.removeAttribute('src');}
   syncHeight();return flight;
 }
 find('logo').addEventListener('error',()=>{find('logo').hidden=true;});
 return {select,clear,selected,update};
})();
