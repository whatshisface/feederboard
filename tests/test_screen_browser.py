"""Touchscreen behavior in Chromium, with local fixtures and no provider calls."""
import base64
import html
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from feederboard.screen.app import BoardServer
from feederboard.screen.wifi import WifiError
from feederboard.core import AppConfig, load_config
from feederboard.core.control import ControlState


# The browser requests only this local transparent tile fixture.
TILE = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6L8AAAAASUVORK5CYII=')


class FixtureTiles:
    def get(self, *_):
        return TILE, 3600


def snapshot():
    latitude, longitude = 38.8512, -77.0402  # DCA
    flights = []
    for index in range(18):
        flights.append(dict(
            hex_id=f'ABC{index:03}', flight=f'AA{123 + index}', airline='American Airlines',
            origin='Ronald Reagan Washington National Airport', origin_city='Washington',
            destination='London Heathrow Airport', destination_city='London',
            latitude=latitude + .05 if index == 0 else 45 + index / 100,
            longitude=longitude + .08 if index == 0 else -70,
            altitude_ft=12000 + index * 100, speed_kts=250, distance_nm=6 + index,
            aircraft_type='B738', registration='N123XY', bearing_deg=90,
            track_deg=45, vertical_rate_fpm=500, position_age_seconds=0,
            priority=index == 0, color=[255, 47, 61], icon='plane', logo=None, trail=[],
        ))
    return dict(updated_at=time.time(), flights=flights, detail_flights=[], tracked=len(flights),
                feed=dict(connected=True, message_age_seconds=0, mode='live', finished=False),
                screen=True, gathering=True, page_seconds=12,
                scene=dict(mode='list', visit=0, neighbors={
                    'next':dict(mode='map',visit=1,zoom=2,radius_miles=25),
                    'previous':dict(mode='map',visit=0,zoom=5,radius_miles=50)}),
                map=dict(latitude=latitude, longitude=longitude, brightness=45,
                         details=True, position_stale_seconds=60, attribution='Fixture map', runways=[]))


PROBE = r'''
<script>
setTimeout(async () => {
 const checks=[];
 const check=(name,ok,detail='')=>{checks.push({name,ok:!!ok,detail});document.body.dataset.testResults=JSON.stringify({checks,finished:false});};
 try {
  // Headless virtual time can skip native compositor frames; keep gesture frames deterministic.
  window.requestAnimationFrame=callback=>setTimeout(()=>callback(performance.now()),16);
  window.cancelAnimationFrame=id=>clearTimeout(id);
  const tapRequests=[];
  window.fetch=(url,options={})=>{
    if(url==='/api/selection'){tapRequests.push({payload:JSON.parse(options.body),headers:options.headers});return Promise.resolve({ok:true});}
    return new Promise(()=>{}); // Keep async animation assertions on the fixture snapshot.
  };
  data=__SNAPSHOT__; data.updated_at=Date.now()/1000; lastSuccess=Date.now(); render();
  // Keep the fixture feed fresh while virtual time advances through animations.
  setInterval(()=>{lastSuccess=Date.now();data.updated_at=Date.now()/1000;},500);
  const selected=()=>FlightDetail.selected();
  const rows=()=>[...document.querySelectorAll('[data-flight-id]')];
  const row=id=>document.querySelector(`[data-flight-id="${id}"]`);
  const detail=()=>document.getElementById('flight-detail');
  const scene=(mode,visit=0)=>{interactionUntil=0;heldScene=null;data.scene=mode==='map'?{mode,visit,zoom:5,radius_miles:50}:{mode,visit};render();};
  const click=(target,x=0,y=0)=>target.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:x,clientY:y}));
  const firstLabel=data.flights[0].flight,secondLabel=data.flights[1].flight;
  data.flights[0].flight='ABC000';data.flights[1].flight='ABC001';
  const ordered=listFlights();
  check('priority hex stays first and ordinary hex moves last without changing map order',
        ordered[0].hex_id==='ABC000'&&ordered.at(-1).hex_id==='ABC001'&&data.flights[1].hex_id==='ABC001');
  data.flights[0].flight=firstLabel;data.flights[1].flight=secondLabel;
  const initialRows=rows().length;
  check('initial panel hidden',!selected()&&detail().hidden);
  row('ABC000').click();
  check('row click selects aircraft',selected()==='ABC000');
  check('tap queues selected lookup with local token',tapRequests.length===1&&tapRequests[0].payload.hex_id==='ABC000'&&!!tapRequests[0].headers['X-Feederboard-Token']&&tapRequests[0].headers['X-Feederboard-Token']!=='__FLIGHT_SELECTION_TOKEN__');
  check('panel visible',!detail().hidden&&document.body.classList.contains('flight-selected'));
  const panelRect=detail().getBoundingClientRect();
  check('panel fits content with small margins',panelRect.height<innerHeight/4&&Math.abs(panelRect.bottom-innerHeight)<2,
        {height:panelRect.height,viewport:innerHeight});
  const panelStyle=getComputedStyle(detail());
  check('small vertical panel margins',parseFloat(panelStyle.paddingTop)===8&&parseFloat(panelStyle.paddingBottom)===8);
  check('list has fewer rows',rows().length<initialRows,{before:initialRows,after:rows().length});
  check('panel shows full route and identity',detail().textContent.includes('AA123')&&detail().textContent.includes('Heathrow')&&detail().textContent.includes('N123XY'));
  const original=data.flights[0];
  data.flights[0]={...original,flight:'N1DS',registration:'N1DS',airline:'',aircraft_type:null,origin:'',destination:'',
    origin_city:null,destination_city:null,altitude_ft:0,speed_kts:null,track_deg:null,vertical_rate_fpm:null,bearing_deg:null};
  render();
  check('missing values leave blank cells',row('ABC000').children[3].textContent==='0'&&!row('ABC000').children[4].textContent);
  check('sparse panel hides route and duplicate registration',detail().querySelector('.detail-route').hidden&&detail().querySelector('.detail-aircraft').hidden);
  check('sparse metrics keep zero and remove missing units',detail().querySelectorAll('.detail-metrics>div:not([hidden])').length===2&&document.getElementById('detail-altitude').textContent==='0');
  data.flights[0].destination='Heathrow';render();
  check('single endpoint shows only To',!detail().querySelector('.detail-route').hidden&&detail().querySelector('.detail-route-arrow').hidden&&detail().innerText.includes('Heathrow'));
  data.flights[0]=original;render();
  check('complete route returns on refresh',!detail().querySelector('.detail-route-arrow').hidden);
  check('priority flight number uses map color',getComputedStyle(row('ABC000').querySelector('.ident .primary')).color==='rgb(255, 47, 61)');
  data.flights[1].color=[0,196,255];render();
  check('other flight number uses its own map color',getComputedStyle(row('ABC001').querySelector('.ident .primary')).color==='rgb(0, 196, 255)');
  const beforeSwipes=tapRequests.length;
  const swipe=async (target,dx,dy=0,hold=false)=>{
    const box=target.getBoundingClientRect(),x=box.left+250,y=box.top+20;
    const send=(type,px,py)=>target.isConnected?target.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:9,pointerType:'touch',isPrimary:true,button:0,buttons:type==='pointerup'?0:1,clientX:px,clientY:py})):document.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:9,pointerType:'touch',isPrimary:true,button:0,clientX:px,clientY:py}));
    const originalLeft=document.getElementById('rows').getBoundingClientRect().left;
    send('pointerdown',x,y);
    send('pointermove',x+dx,y+dy);
    if(target.closest('#board')&&Math.abs(dx)>16&&Math.abs(dx)>1.5*Math.abs(dy)){
      check('page follows finger distance',Math.abs(document.getElementById('rows').getBoundingClientRect().left-originalLeft-dx)<1);
      check('neighbor page revealed during drag',!!document.querySelector('.swipe-preview'));
    }
    if(hold){const savedPage=page;deadline=Date.now()-1;render();check('automatic page waits during swipe',page===savedPage);}
    send('pointerup',x+dx,y+dy);
    if(document.querySelector('.swipe-preview')){
      check('release uses a slide transition',document.getElementById('rows').style.transition.includes('transform'));
      for(let i=0;i<30&&document.querySelector('.swipe-preview');i++)await new Promise(resolve=>setTimeout(resolve,20));
      check('animation settles without leftover overlay',!document.querySelector('.swipe-preview'));
    }
  };
  await swipe(row('ABC000'),-160,0,true);
  check('swipe left advances without selecting or closing',page===1&&selected()==='ABC000');
  check('manual page gets full automatic dwell',deadline-Date.now()>11000);
  await swipe(document.getElementById('rows'),160);
  check('swipe right returns to previous page',page===0&&selected()==='ABC000');
  await swipe(document.getElementById('rows'),160);
  check('swipe right wraps to last page',page===Math.ceil(data.flights.length/capacity)-1);
  await swipe(document.getElementById('rows'),-160);
  check('swipe left wraps to first page',page===0);
  await swipe(document.getElementById('rows'),-30);
  check('short swipe snaps back without paging or closing',page===0&&selected()==='ABC000'&&!document.getElementById('rows').style.transform);
  await swipe(document.getElementById('rows'),10,140);
  check('vertical drag does not page or close details',page===0&&selected()==='ABC000');
  await swipe(detail(),-160);
  check('panel swipe does not change list or close details',page===0&&selected()==='ABC000');
  check('swipes do not queue selected lookups',tapRequests.length===beforeSwipes);
  const listBox=document.getElementById('rows').getBoundingClientRect();
  document.getElementById('rows').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:19,pointerType:'touch',isPrimary:true,button:0,clientX:listBox.left+250,clientY:listBox.top+20}));
  document.dispatchEvent(new PointerEvent('lostpointercapture',{bubbles:true,pointerId:19}));
  deadline=Date.now()-1;render();
  check('lost capture preserves interaction pause',page===0&&selected()==='ABC000');
  interactionUntil=0;render();
  check('automatic paging resumes after interaction pause',page===1&&selected()==='ABC000');
  changeListPage(-1);
  data.flights[0].altitude_ft=23100; render();
  check('selected telemetry updates',detail().textContent.includes('23,100'));
  deadline=Date.now()-1;render();
  check('selection survives list page change',selected()==='ABC000'&&!row('ABC000'));
  const dragTarget=document.getElementById('rows'),dragBox=dragTarget.getBoundingClientRect();
  const dragPointer=type=>new PointerEvent(type,{bubbles:true,pointerId:29,pointerType:'touch',isPrimary:true,button:0,clientX:dragBox.left+(type==='pointerdown'?250:130),clientY:dragBox.top+20});
  dragTarget.dispatchEvent(dragPointer('pointerdown'));dragTarget.dispatchEvent(dragPointer('pointermove'));
  check('pending drag has adjacent preview',!!document.querySelector('.swipe-preview'));
  scene('map');
  check('mode change cancels pending page animation',!document.querySelector('.swipe-preview')&&!document.getElementById('rows').style.transform);
  document.dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerId:29}));
  check('selection survives map switch',selected()==='ABC000'&&!detail().hidden);
  const savedPage=page,beforePans=tapRequests.length;
  const panMap=async (dx,dy)=>{
    const surface=document.getElementById('map-overlay'),rect=surface.getBoundingClientRect();
    const x=rect.left+250,y=rect.top+120;
    const send=(type,px,py)=>surface.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:49,pointerType:'touch',isPrimary:true,button:0,buttons:type==='pointerup'?0:1,clientX:px,clientY:py}));
    const before=FlightMap.currentView(),oldTiles=[...document.querySelectorAll('#map-tiles img')].map(image=>image.src).join('|');
    send('pointerdown',x,y);send('pointermove',x+dx,y+dy);
    await new Promise(requestAnimationFrame);
    const after=FlightMap.currentView(),a=FlightMap.point(data.map.latitude,data.map.longitude,before),b=FlightMap.point(data.map.latitude,data.map.longitude,after);
    check('map follows finger in both axes',Math.abs(b[0]-a[0]-dx)<.01&&Math.abs(b[1]-a[1]-dy)<.01);
    check('pan preserves zoom and ground scale',after.z===before.z&&after.scale===before.scale);
    check('pan reuses tiles during drag',[...document.querySelectorAll('#map-tiles img')].map(image=>image.src).join('|')===oldTiles&&document.getElementById('map-tiles').style.transform.includes('translate('));
    send('pointerup',x+dx,y+dy);await new Promise(requestAnimationFrame);
    check('pan release settles tile layer',document.getElementById('map-tiles').style.transform==='');
    const icon=FlightMap.point(data.flights[0].latitude,data.flights[0].longitude,FlightMap.currentView());
    check('aircraft hit target follows pan',FlightMap.hitTest(rect.left+icon[0],rect.top+icon[1])==='ABC000');
  };
  await panMap(-160,90);
  check('map drag does not page, close details or request lookups',page===savedPage&&selected()==='ABC000'&&tapRequests.length===beforePans);
  const panned=FlightMap.currentView();render();
  check('pan survives live snapshot redraw',FlightMap.currentView().center.every((v,i)=>Math.abs(v-panned.center[i])<1e-9));
  const planeBox=document.getElementById('map-scene').getBoundingClientRect(),planePosition=FlightMap.point(data.flights[0].latitude,data.flights[0].longitude,panned);
  const planePointer=(type,dx=0)=>document.getElementById('map-overlay').dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:59,pointerType:'touch',isPrimary:true,button:0,buttons:type==='pointerup'?0:1,clientX:planeBox.left+planePosition[0]+dx,clientY:planeBox.top+planePosition[1]}));
  planePointer('pointerdown');planePointer('pointermove',70);planePointer('pointerup',70);
  await new Promise(requestAnimationFrame);
  check('drag starting on aircraft does not pan or select',FlightMap.currentView().center.every((v,i)=>Math.abs(v-panned.center[i])<1e-9)&&tapRequests.length===beforePans);
  scene('list',10);scene('map',10);
  const recentered=FlightMap.currentView(),resetObserver=FlightMap.point(data.map.latitude,data.map.longitude,recentered);
  check('next map visit resets center',Math.abs(resetObserver[0]-recentered.width/2)<.01&&Math.abs(resetObserver[1]-recentered.height/2)<.01);
  let box=document.getElementById('map-scene').getBoundingClientRect();
  check('map uses space above measured panel',Math.abs(box.height+detail().getBoundingClientRect().height-innerHeight)<2&&box.top===0,
        {height:box.height,viewport:innerHeight});
  const full=FlightMap.camera(data.map.latitude,data.map.longitude,50,innerWidth,innerHeight);
  const partial=FlightMap.camera(data.map.latitude,data.map.longitude,50,box.width,box.height);
  check('map scale does not change',full.z===partial.z&&Math.abs(full.scale-partial.scale)<1e-9);
  const observer=FlightMap.point(data.map.latitude,data.map.longitude,partial);
  check('observer centered above panel',Math.abs(observer[0]-box.width/2)<.01&&Math.abs(observer[1]-box.height/2)<.01);
  const mapSurface=document.getElementById('map-overlay');
  const pinchZoom=async (initial,final)=>{
    const rect=mapSurface.getBoundingClientRect(),cx=rect.left+rect.width/2,cy=rect.top+rect.height/2;
    const send=(type,id,x)=>mapSurface.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:id,pointerType:'touch',isPrimary:id===71,button:0,buttons:type==='pointerup'?0:1,clientX:x,clientY:cy}));
    const oldTiles=[...document.querySelectorAll('#map-tiles img')].map(image=>image.src).join('|');
    send('pointerdown',71,cx-initial/2);send('pointerdown',72,cx+initial/2);
    send('pointermove',71,cx-final/2);send('pointermove',72,cx+final/2);
    await new Promise(requestAnimationFrame);
    check('pinch scales existing tiles without requesting intermediate levels',[...document.querySelectorAll('#map-tiles img')].map(image=>image.src).join('|')===oldTiles&&document.getElementById('map-tiles').style.transform.includes('scale('));
    const radius=FlightMap.currentRadius();
    send('pointerup',71,cx-final/2);send('pointerup',72,cx+final/2);
    await new Promise(requestAnimationFrame);
    check('pinch release settles tile layer',document.getElementById('map-tiles').style.transform==='');
    return radius;
  };
  check('native browser map gestures disabled',getComputedStyle(document.getElementById('map-scene')).touchAction==='none');
  const beforePinches=tapRequests.length;
  const spreadRadius=await pinchZoom(100,200);
  check('spreading fingers zooms in',Math.abs(spreadRadius-25)<.01);
  check('pinch does not close selected flight',selected()==='ABC000'&&!detail().hidden);
  const zoomed=FlightMap.camera(data.map.latitude,data.map.longitude,spreadRadius,box.width,box.height);
  const zoomedIcon=FlightMap.point(data.flights[0].latitude,data.flights[0].longitude,zoomed);
  check('icon hit testing follows pinched zoom',FlightMap.hitTest(box.left+zoomedIcon[0],box.top+zoomedIcon[1])==='ABC000');
  render();check('manual zoom survives live snapshot redraw',Math.abs(FlightMap.currentRadius()-25)<.01);
  const squeezedRadius=await pinchZoom(200,100);
  check('pinching fingers together zooms out',Math.abs(squeezedRadius-50)<.01);
  await pinchZoom(100,200);
  scene('list',3);scene('map',3);
  check('next map visit restores configured zoom',Math.abs(FlightMap.currentRadius()-50)<.01);
  check('pinches and mode changes do not queue selected lookups',tapRequests.length===beforePinches);
  document.getElementById('detail-close').click();
  check('close button clears selection',!selected()&&detail().hidden);
  box=document.getElementById('map-scene').getBoundingClientRect();
  check('map returns to full height',Math.abs(box.height-innerHeight)<2);
  const mapView=FlightMap.camera(data.map.latitude,data.map.longitude,50,box.width,box.height);
  const icon=FlightMap.point(data.flights[0].latitude,data.flights[0].longitude,mapView);
  check('map icon hit target',FlightMap.hitTest(box.left+icon[0],box.top+icon[1])==='ABC000');
  click(document.getElementById('map-overlay'),box.left+icon[0],box.top+icon[1]);
  check('map icon click selects',selected()==='ABC000');
  scene('list',1);
  row('ABC001').click();
  check('tapping another row changes selection',selected()==='ABC001'&&detail().textContent.includes('AA124'));
  scene('map',1);
  check('off-map flight remains selected',selected()==='ABC001'&&!detail().hidden);
  click(detail(),20,innerHeight-20);
  check('panel background tap closes',!selected());
  scene('list',2);
  const touchRow=row('ABC000'),rect=touchRow.getBoundingClientRect();
  touchRow.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:7,pointerType:'touch',isPrimary:true,
      button:0,buttons:1,clientX:rect.left+30,clientY:rect.top+20}));
  render(); // The live refresh replaces the row between touch-down and release.
  document.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:7,pointerType:'touch',isPrimary:true,
      button:0,buttons:0,clientX:rect.left+30,clientY:rect.top+20}));
  check('touch survives live row replacement',selected()==='ABC000');
  click(document.querySelector('header'),20,20);
  check('empty list space closes',!selected());
  row('ABC000').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
  check('keyboard selects row',selected()==='ABC000');
  data.detail_flights=[{...data.flights.find(f=>f.hex_id==='ABC000'),altitude_ft:24100}];
  data.flights=data.flights.filter(f=>f.hex_id!=='ABC000');render();
  check('supplemental fresh flight remains selected',selected()==='ABC000'&&!detail().hidden);
  check('supplemental flight telemetry updates',detail().textContent.includes('24,100'));
  data.screen=false;render();
  check('screen off hides panel without clearing fresh selection',selected()==='ABC000'&&detail().hidden);
  data.screen=true;render();
  check('screen on restores selected panel',selected()==='ABC000'&&!detail().hidden);
  data.detail_flights=[];render();
  check('removed aircraft closes panel',!selected()&&detail().hidden);
  row('ABC001').click();lastSuccess=Date.now()-6000;render();
  check('stale local data closes panel',!selected()&&detail().hidden);
  check('page has no overflow',document.documentElement.scrollWidth<=innerWidth&&document.documentElement.scrollHeight<=innerHeight);
  document.body.dataset.testResults=JSON.stringify({checks,finished:true});
 } catch(error) {
  document.body.dataset.testResults=JSON.stringify({checks,finished:true,error:String(error),stack:error.stack});
 }
},200);
</script>
'''


SETTINGS_PROBE = r'''
<script>
setTimeout(async()=>{
 const checks=[];
 const check=(name,ok)=>{checks.push({name,ok:!!ok});document.body.dataset.testResults=JSON.stringify({checks,finished:false});};
 try{
  window.requestAnimationFrame=callback=>setTimeout(()=>callback(performance.now()),16);
  window.cancelAnimationFrame=id=>clearTimeout(id);
  const nativeFetch=window.fetch.bind(window);let writes=0,lookups=0;
  window.fetch=(url,options={})=>{
   if(url==='/api/settings'){if(options.method==='POST')writes++;return nativeFetch(url,options);}
   if(url.startsWith('/api/wifi/'))return nativeFetch(url,options);
   if(url==='/api/selection'){lookups++;return Promise.resolve({ok:true});}
   return new Promise(()=>{});
  };
  data=__SNAPSHOT__;data.updated_at=Date.now()/1000;lastSuccess=Date.now();render();
  setInterval(()=>{lastSuccess=Date.now();data.updated_at=Date.now()/1000;},500);
  const wait=async condition=>{for(let i=0;i<100&&!condition();i++)await new Promise(resolve=>setTimeout(resolve,20));if(!condition())throw new Error('Timed out waiting for settings');};
  const get=id=>document.getElementById('settings-'+id),input=key=>document.getElementById('setting-'+key);
  const tab=id=>document.querySelector(`#settings-tabs [data-tab="${id}"]`).click();
  const key=label=>[...get('keyboard').querySelectorAll('button')].find(button=>button.textContent===label).click();
  document.querySelector('[data-flight-id="ABC000"]').click();const selected=FlightDetail.selected();
  check('settings menu starts invisible',!get('trigger').classList.contains('revealed')&&get('overlay').hidden);
  get('trigger').click();check('first tap reveals menu only',get('trigger').classList.contains('revealed')&&get('overlay').hidden);
  get('trigger').click();await wait(()=>input('latitude')&&!get('save').disabled);
  check('second tap opens overlay',!get('overlay').hidden&&FlightSettings.isOpen());
  check('background views are inert',document.getElementById('board').inert&&document.getElementById('map-scene').inert);
  document.querySelector('[data-flight-id="ABC001"]').click();
  check('overlay prevents background selection',FlightDetail.selected()===selected&&lookups===1);
  check('all requested categories available',get('tabs').children.length===6);
  tab('location');input('latitude').focus();
  check('focusing coordinate opens keypad',!get('keyboard').hidden);
  key('Clear');for(const character of '39.25')key(character);key('Done');
  check('touch keypad edits decimal coordinate',input('latitude').value==='39.25'&&get('keyboard').hidden);
  check('edits remain unsaved',get('status').textContent==='Unsaved changes'&&writes===0);
  data.scene={mode:'map',visit:10,zoom:2,radius_miles:50};render();
  check('map changes behind persistent overlay',!document.getElementById('map-scene').hidden&&!get('overlay').hidden&&input('latitude').value==='39.25');
  const bounds=get('dialog').getBoundingClientRect();
  check('overlay is above map',get('dialog').contains(document.elementFromPoint(bounds.left+bounds.width/2,bounds.top+20)));
  data.scene={mode:'list',visit:11};render();const previous=page;deadline=Date.now()-1;render();
  check('automatic list paging continues under overlay',page!==previous&&!get('overlay').hidden&&input('latitude').value==='39.25');
  tab('filters');input('priority_flights').focus();key('Clear');
  for(const character of 'AAL123')key(character);key(',');for(const character of 'UAL456')key(character);key('Done');
  check('touch keyboard edits flight identifiers',input('priority_flights').value==='AAL123, UAL456');
  get('save').click();await wait(()=>get('status').textContent==='Saved and applied.');
  check('save completes without dismissing overlay',writes===1&&!get('overlay').hidden&&!get('save').disabled);
  check('successful save keeps selected flight',FlightDetail.selected()===selected&&lookups===1);
  tab('location');check('saved values are reloaded',input('latitude').value==='39.25');
  const locationSource=input('screen_location_source');
  check('location source defaults to manual',locationSource.value==='manual');
  FlightSettings.updateLocation({automatic:true,source:'manual'});
  check('location shows the manual fallback while acquiring GPS',get('location-status').textContent.includes('Waiting for GPS'));
  FlightSettings.updateLocation({automatic:true,source:'gps',latitude:30.12345,longitude:-81.54321});
  check('live GPS status preserves the saved manual coordinates',get('location-status').textContent.includes('30.12345')&&input('latitude').value==='39.25');
  input('latitude').value='91';input('latitude').dispatchEvent(new Event('input',{bubbles:true}));get('save').click();
  await wait(()=>get('status').classList.contains('error'));
  check('validation error keeps edits visible',input('latitude').value==='91'&&!get('overlay').hidden);
  get('reload').click();await wait(()=>input('latitude')?.value==='39.25'&&!get('save').disabled);
  check('reload recovers saved settings',!get('status').classList.contains('error'));
  input('latitude').focus();get('dialog').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check('escape dismisses keyboard first',get('keyboard').hidden&&!get('overlay').hidden);
  get('dialog').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check('escape closes overlay and restores background',get('overlay').hidden&&!document.getElementById('board').inert&&FlightDetail.selected()===selected);
  get('trigger').click();await wait(()=>input('latitude')&&!get('save').disabled);
  tab('location');input('latitude').focus();key('Clear');for(const character of '-38.5')key(character);
  check('touch keypad supports negative coordinates',input('latitude').value==='-38.5');
  const dialogBounds=get('dialog').getBoundingClientRect();
  check('dialog stays within viewport with keyboard',dialogBounds.top>=0&&dialogBounds.bottom<=innerHeight+1&&document.documentElement.scrollWidth<=innerWidth);
  const yamlWrites=writes;
  tab('wifi');
  const rows=()=>get('wifi-networks').querySelectorAll('button'),password=get('wifi-password');
  const wifiStatus=()=>get('wifi-status').textContent;
  check('Wi-Fi has separate scan and connect controls',!get('wifi-actions').hidden&&get('actions').hidden&&get('wifi-connect').disabled);
  get('wifi-scan').click();await wait(()=>rows().length===2);
  check('scan renders network names as text',rows()[0].textContent.includes('Cafe <b>')&&!rows()[0].querySelector('b'));
  rows()[0].click();
  check('open Wi-Fi skips password entry',get('wifi-credentials').hidden&&!get('wifi-connect').disabled);
  get('wifi-connect').click();await wait(()=>wifiStatus().startsWith('Connected'));
  check('open Wi-Fi reports connected',rows()[0].textContent.includes('Connected'));
  rows()[1].click();
  check('secured Wi-Fi opens the keyboard for a masked password',!get('wifi-credentials').hidden&&!get('keyboard').hidden&&password.type==='password');
  const toggle=get('wifi-password-toggle');
  for(const character of 'incrrect')key(character);
  password.setSelectionRange(3,3);
  toggle.click();key('o');
  check('show password preserves the cursor and touch keyboard',password.type==='text'&&password.value==='incorrect'&&!get('keyboard').hidden&&toggle.textContent==='Hide password');
  toggle.click();
  check('hide password masks the same value',password.type==='password'&&password.value==='incorrect'&&toggle.textContent==='Show password');
  toggle.click();
  get('wifi-connect').click();await wait(()=>get('wifi-status').classList.contains('error'));
  check('failed connection clears and masks the password for retry',password.value===''&&password.type==='password'&&!get('wifi-connect').disabled);
  password.focus();key('ABC');key('M');key('abc');key('y');key('Space');key('!#?');key('!');key('\\');key('abc');
  for(const character of 'wifi')key(character);
  key('Done');get('wifi-connect').click();await wait(()=>wifiStatus()==='Connected to Home.');
  check('touch keyboard enters mixed case, spaces and symbols',rows()[1].textContent.includes('Connected')&&password.value===''&&get('wifi-credentials').hidden);
  tab('location');
  check('Wi-Fi preserves unrelated configuration drafts',input('latitude').value==='-38.5'&&writes===yamlWrites);
  check('touch settings do not start aircraft lookups',lookups===1);
  document.body.dataset.testResults=JSON.stringify({checks,finished:true});
 }catch(error){document.body.dataset.testResults=JSON.stringify({checks,finished:true,error:String(error),stack:error.stack});}
},200);
</script>
'''


PAUSE_PROBE = r'''
<script>
setTimeout(async()=>{
 const checks=[];
 const check=(name,ok)=>{checks.push({name,ok:!!ok});document.body.dataset.testResults=JSON.stringify({checks,finished:false});};
 try{
  let clock=1000;Object.defineProperty(performance,'now',{configurable:true,value:()=>clock});
  const requests=[];
  window.fetch=(url,options={})=>{
   if(options.method==='POST'){requests.push({url,options});return Promise.resolve({ok:true});}
   return new Promise(()=>{});
  };
  data=__SNAPSHOT__;lastSuccess=Date.now();data.updated_at=Date.now()/1000;render();
  const get=id=>document.getElementById(id),selected=()=>FlightDetail.selected();
  const pointer=(target,type,id=91,x=30,y=20)=>target.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:id,pointerType:'touch',isPrimary:true,button:0,buttons:type==='pointerup'?0:1,clientX:x,clientY:y}));
  const tap=target=>{const rect=target.getBoundingClientRect(),x=rect.left+30,y=rect.top+20;pointer(target,'pointerdown',91,x,y);pointer(target,'pointerup',91,x,y);};
  const interactions=()=>requests.filter(request=>request.url==='/api/interaction');
  check('rotation starts unpaused',!rotationPaused());
  data.scene={mode:'map',visit:1,zoom:5,radius_miles:50};
  tap(document.querySelector('[data-flight-id="ABC000"]'));
  check('touch holds last rendered scene across pending snapshot',heldScene.mode==='list'&&get('map-scene').hidden);
  check('flight touch starts sixty second pause',interactionUntil===clock+60000);
  check('flight selection still works',selected()==='ABC000');
  check('pause is sent to backend on press and release',interactions().length===2);
  check('pause requests use local token and fixed duration',interactions().every(request=>request.options.body==='{}'&&!!request.options.headers['X-Feederboard-Token']));
  const heldPage=page;deadline=Date.now()-1;render();
  check('automatic list page is held',page===heldPage);
  data.flights[0].altitude_ft=33100;render();
  check('live flight telemetry continues while held',get('flight-detail').textContent.includes('33,100'));
  data.scene={mode:'map',visit:1,zoom:5,radius_miles:50};render();
  check('in flight scene snapshot does not switch touched list',get('map-scene').hidden&&!get('board').hidden);
  clock+=59000;render();
  check('pause is still active before sixty seconds',rotationPaused()&&page===heldPage);
  tap(document.querySelector('header'));
  check('empty space touch restarts full pause',interactionUntil===clock+60000);
  check('empty space tap still closes flight details',!selected());
  clock+=1001;deadline=Date.now()-1;render();
  check('repeated touch extends past original expiry',rotationPaused()&&get('map-scene').hidden);
  changeListPage(1);
  check('manual page change remains available while held',page===1&&rotationPaused());
  clock=interactionUntil;render();
  check('automatic modes resume after inactivity',!rotationPaused()&&!get('map-scene').hidden);
  tap(get('map-overlay'));
  check('map background touch also pauses rotation',rotationPaused()&&heldScene.mode==='map');
  data.scene={mode:'list',visit:2};render();
  check('map stays visible through incoming list phase',!get('map-scene').hidden&&get('board').hidden);
  const expiry=interactionUntil,count=interactions().length;
  clock+=1000;tap(get('settings-trigger'));get('settings-trigger').click();
  check('revealing configuration does not extend pause',interactionUntil===expiry&&interactions().length===count);
  tap(get('settings-trigger'));get('settings-trigger').click();
  check('opening configuration does not extend pause',interactionUntil===expiry&&interactions().length===count&&!get('settings-overlay').hidden);
  tap(get('settings-dialog'));
  check('configuration touches do not extend pause',interactionUntil===expiry&&interactions().length===count);
  clock=expiry+1;render();
  check('background mode resumes with configuration open',!get('board').hidden&&!get('settings-overlay').hidden);
  deadline=Date.now()-1;render();
  check('background automatic pages run during configuration',page===1);
  get('settings-close').click();
  check('closing configuration does not start pause',!rotationPaused()&&get('settings-overlay').hidden);
  tap(document.querySelector('header'));
  data.screen=false;render();
  check('schedule blanking still applies during pause',get('board').hidden&&get('map-scene').hidden);
  data.screen=true;render();
  check('display returns without ending touch pause',!get('board').hidden&&rotationPaused());
  const before=interactions().length;const target=document.querySelector('header');
  pointer(target,'pointerdown',92);clock+=500;pointer(target,'pointermove',92,30,100);clock+=500;pointer(target,'pointermove',92,30,150);
  check('gesture movement extends pause without per pixel requests',interactionUntil===clock+60000&&interactions().length-before===2);
  clock+=10;pointer(target,'pointerup',92,30,150);
  check('release leaves full sixty second pause',interactionUntil===clock+60000);
  const oldPage=page;clock=interactionUntil;deadline=Date.now()-1;render();
  check('automatic pages resume after final release pause',page!==oldPage&&!rotationPaused());
  check('pause does not cause extra flight lookups',requests.filter(request=>request.url==='/api/selection').length===1);
  document.body.dataset.testResults=JSON.stringify({checks,finished:true});
 }catch(error){document.body.dataset.testResults=JSON.stringify({checks,finished:true,error:String(error),stack:error.stack});}
},200);
</script>
'''


MODE_PROBE = r'''
<script>
setTimeout(async()=>{
 const checks=[];
 const check=(name,ok)=>{checks.push({name,ok:!!ok});document.body.dataset.testResults=JSON.stringify({checks,finished:false});};
 try{
  window.requestAnimationFrame=callback=>setTimeout(()=>callback(performance.now()),16);
  window.cancelAnimationFrame=id=>clearTimeout(id);
  const requests=[];let sequence=0,rejectMode=false;
  window.fetch=(url,options={})=>{
   if(options.method!=='POST')return new Promise(()=>{});
   requests.push({url,options});
   if(url!=='/api/mode')return Promise.resolve({ok:true});
   if(rejectMode)return Promise.resolve({ok:false});
   const payload=JSON.parse(options.body),id=++sequence;
   if(id===1)setTimeout(()=>check('completed slide waits for backend acknowledgment',!!modeMotion?.animationDone&&!!requestedMode),270);
   setTimeout(()=>{data.scene={mode:payload.mode,visit:id,zoom:2,radius_miles:25,manual_request_id:id,
     neighbors:{next:{mode:payload.mode==='map'?'list':'map',visit:id+1,zoom:2,radius_miles:25},previous:{mode:payload.mode==='map'?'list':'map',visit:id-1,zoom:2,radius_miles:25}}};render();},id===1?350:20);
   return Promise.resolve({ok:true,json:async()=>({request_id:id})});
  };
  data=__SNAPSHOT__;data.updated_at=Date.now()/1000;lastSuccess=Date.now();render();
  setInterval(()=>{lastSuccess=Date.now();data.updated_at=Date.now()/1000;},500);
  const get=id=>document.getElementById(id),modes=()=>requests.filter(request=>request.url==='/api/mode');
  const wait=async condition=>{for(let i=0;i<50&&!condition();i++)await new Promise(resolve=>setTimeout(resolve,20));if(!condition())throw Error('Mode acknowledgment timed out');};
  document.querySelector('[data-flight-id="ABC000"]').click();
  const lookups=()=>requests.filter(request=>request.url==='/api/selection').length;
  const initialLookups=lookups();
  const gesture=async(target,dx1,dx2=dx1,dy=0,{cancel=false,third=false,restore=false}={})=>{
   const rect=target.getBoundingClientRect(),cx=rect.left+rect.width/2,cy=rect.top+rect.height/2;
   const send=(type,id,x,y)=>target.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:id,pointerType:'touch',isPrimary:id===101,button:0,buttons:type==='pointerup'?0:1,clientX:x,clientY:y}));
   const before=modes().length,oldMode=renderedScene.mode,detailLeft=get('flight-detail').getBoundingClientRect().left;
   send('pointerdown',101,cx-100,cy);send('pointerdown',102,cx+100,cy);
   if(third)send('pointerdown',103,cx,cy+100);
   send('pointermove',101,cx-100+dx1,cy+dy);send('pointermove',102,cx+100+dx2,cy+dy);
   await new Promise(requestAnimationFrame);
   if(modeMotion&&!modeMotion.settling){
     check('mode view follows two finger drag',Math.abs(modeMotion.source.getBoundingClientRect().left-(dx1+dx2)/2)<1);
     check('neighbor view is revealed during drag',!!document.querySelector('.mode-preview')&&modeMotion.preview.inert&&modeMotion.preview.getAttribute('aria-hidden')==='true');
     const preview=modeMotion.preview.shadowRoot;
     check('neighbor preview contains map or flight rows',!!preview.getElementById('map-overlay')||preview.getElementById('rows').children.length>0);
     check('selected panel remains fixed during mode drag',get('flight-detail').getBoundingClientRect().left===detailLeft);
   }
   if(restore){dx1=-160;dx2=-160;send('pointermove',101,cx-100+dx1,cy);send('pointermove',102,cx+100+dx2,cy);await new Promise(requestAnimationFrame);}
   send(cancel?'pointercancel':'pointerup',101,cx-100+dx1,cy+dy);
   if(modeMotion)check('mode release uses sliding transition',modeMotion.source.style.transition.includes('transform'));
   if(modes().length>before)check('mode waits for acknowledged snapshot',!!requestedMode&&renderedScene.mode===oldMode);
   send('pointerup',102,cx+100+dx2,cy+dy);
   if(third)send('pointerup',103,cx,cy+100);
   if(modes().length>before)await wait(()=>!requestedMode);
   if(modeMotion)await wait(()=>!modeMotion);
   check('mode transition removes preview and transforms',!document.querySelector('.mode-preview')&&!get('board').style.transform&&!get('map-scene').style.transform);
   check('gesture releases all tracked pointers',modePointers.size===0&&!modeGesture);
  };
  check('initial view is list',renderedScene.mode==='list');
  await gesture(get('rows'),-160);
  check('two finger swipe left opens map',!get('map-scene').hidden&&get('board').hidden);
  check('left swipe requests next mode',JSON.parse(modes()[0].options.body).direction===1&&JSON.parse(modes()[0].options.body).mode==='map');
  check('selected details survive mode swipe',FlightDetail.selected()==='ABC000'&&!get('flight-detail').hidden);
  check('manual mode remains under interaction hold',rotationPaused()&&heldScene.mode==='map');
  check('map starts at acknowledged zoom',Math.abs(FlightMap.currentRadius()-25)<.01);
  await gesture(get('map-overlay'),160);
  check('two finger swipe right opens list',!get('board').hidden&&get('map-scene').hidden);
  check('right swipe requests previous mode',JSON.parse(modes()[1].options.body).direction===-1);
  check('list restarts on first page',page===0);
  check('two finger swipe did not leave list preview',!document.querySelector('.swipe-preview'));
  await gesture(get('rows'),-160);
  const before=modes().length,radius=FlightMap.currentRadius();
  await gesture(get('map-overlay'),-80,80);
  check('spreading fingers still zooms map',FlightMap.currentRadius()<radius);
  check('pinch does not switch mode',modes().length===before&&renderedScene.mode==='map');
  await gesture(get('map-overlay'),-80,80,0,{restore:true});
  check('pinch followed by parallel motion stays a pinch',modes().length===before);
  await gesture(get('map-overlay'),0,0,160);
  check('vertical two finger gesture does not switch mode',modes().length===before);
  await gesture(get('map-overlay'),40);
  check('short two finger gesture does not switch mode',modes().length===before);
  await gesture(get('map-overlay'),-160,-160,0,{cancel:true});
  check('canceled gesture does not switch mode',modes().length===before);
  await gesture(get('map-overlay'),-160,-160,0,{third:true});
  check('three finger gesture does not switch mode',modes().length===before);
  await gesture(get('flight-detail'),-160);
  check('mode swipe works on detail panel',renderedScene.mode==='list'&&FlightDetail.selected()==='ABC000');
  rejectMode=true;await gesture(get('rows'),-160);rejectMode=false;
  check('failed mode request slides back to source',renderedScene.mode==='list'&&!modeMotion&&!requestedMode);
  const menuCount=modes().length,interactions=requests.filter(request=>request.url==='/api/interaction').length;
  get('settings-trigger').click();get('settings-trigger').click();
  await gesture(get('settings-dialog'),-160);
  check('configuration gesture does not change modes',modes().length===menuCount&&!get('settings-overlay').hidden);
  check('configuration gesture does not extend touch pause',requests.filter(request=>request.url==='/api/interaction').length===interactions);
  check('mode gestures do not queue selected flight lookups',lookups()===initialLookups);
  check('mode requests include local token',modes().every(request=>!!request.options.headers['X-Feederboard-Token']));
  document.body.dataset.testResults=JSON.stringify({checks,finished:true});
 }catch(error){document.body.dataset.testResults=JSON.stringify({checks,finished:true,error:String(error),stack:error.stack});}
},200);
</script>
'''


@unittest.skipUnless(shutil.which('chromium'), 'Chromium is optional for browser integration tests')
class ScreenBrowserTests(unittest.TestCase):
    def test_two_finger_swipes_change_modes_without_breaking_pinch_or_selection(self):
        self.run_probe(MODE_PROBE)

    def test_non_configuration_touch_pauses_modes_and_pages_for_sixty_seconds(self):
        self.run_probe(PAUSE_PROBE)

    def test_touch_selection_layout_and_lifecycle(self):
        self.run_probe(PROBE)

    def test_configuration_overlay_touch_edit_save_and_mode_changes(self):
        def network_manager(request):
            if request['action'] == 'scan':
                return {'networks': [
                    dict(name='Cafe <b>', security='open', signal=70, connected=False, saved=False, device='wifi'),
                    dict(name='Home', security='personal', signal=60, connected=False, saved=False, device='wifi'),
                ]}
            if request['password'] == 'incorrect':
                raise WifiError('Could not connect. Try again.', 502)
            expected = '' if request['network']['security'] == 'open' else 'My !\\wifi'
            self.assertEqual(request['password'], expected)
            return {'saved': True}

        with TemporaryDirectory() as folder:
            path=Path(folder)/'settings.yaml'
            control=ControlState(AppConfig(config=str(path)))
            with patch('feederboard.screen.wifi.run_network_manager', side_effect=network_manager):
                self.run_probe(SETTINGS_PROBE,control=control)
            saved=load_config(str(path),required=True)
            self.assertEqual(saved['latitude'],39.25)
            self.assertEqual(saved['priority_flights'],('AAL123','UAL456'))
            self.assertEqual(control.settings()[1],1)

    def run_probe(self, source, control=None, capture=None):
        fixture=snapshot()
        with TemporaryDirectory(prefix='feederboard-touch-browser-') as temporary, BoardServer(0, FixtureTiles(),control=control) as server:
            server.publish(fixture)
            probe=source.replace('__SNAPSHOT__',json.dumps(fixture)).encode('utf-8')
            server._html=server._html.replace(b'</html>',probe+b'</html>')
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                command=[shutil.which('chromium'),'--headless','--disable-gpu','--disable-background-networking',
                         '--password-store=basic','--no-first-run','--no-default-browser-check',
                         '--force-device-scale-factor=1',f'--user-data-dir={temporary}/profile',
                         '--window-size=1920,1200','--virtual-time-budget=5000','--dump-dom',
                         f'http://127.0.0.1:{server.server_port}/']
                # Opt in only for local-fixture tests on restricted CI runners.
                if os.environ.get('FEEDERBOARD_TEST_NO_SANDBOX') == '1':
                    command.insert(1,'--no-sandbox')
                if capture:
                    command.insert(-1,'--screenshot='+capture)
                process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                         text=True,start_new_session=True)
                try:
                    # The virtual-time budget starts after browser initialization;
                    # cold hosted runners can spend over 30 real seconds starting up.
                    output,errors=process.communicate(timeout=60)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid,signal.SIGTERM)
                    try:
                        output,errors=process.communicate(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid,signal.SIGKILL)
                        output,errors=process.communicate()
                    self.fail('Headless Chromium timed out:\n'+errors)
                self.assertEqual(process.returncode,0,errors)
                match=re.search(r'data-test-results="([^"]+)"',output)
                self.assertIsNotNone(match,'Browser probe did not finish: '+errors)
                result=json.loads(html.unescape(match.group(1)))
                self.assertNotIn('error',result,result)
                self.assertTrue(result.get('finished'), 'Browser probe stopped after: '+json.dumps(result['checks'][-3:]))
                self.assertGreaterEqual(len(result['checks']),20,result)
                failures=[check for check in result['checks'] if not check['ok']]
                self.assertEqual(failures,[],json.dumps(failures,indent=2))
            finally:
                server.shutdown()
                worker.join(timeout=3)


if __name__=='__main__':
    unittest.main()
