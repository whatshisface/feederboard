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

from feederboard.screen.app import BoardServer
from feederboard.core import AppConfig, load_config
from feederboard.core.control import ControlState


# The browser requests only this local transparent tile fixture.
TILE = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6L8AAAAASUVORK5CYII=')


class FixtureTiles:
    def get(self, *_):
        return TILE, 3600


def snapshot():
    flights = []
    for index in range(18):
        flights.append(dict(
            hex_id=f'ABC{index:03}', flight=f'AA{123 + index}', airline='American Airlines',
            origin='Ronald Reagan Washington National Airport', origin_city='Washington',
            destination='London Heathrow Airport', destination_city='London',
            latitude=38.90644 if index == 0 else 45 + index / 100,
            longitude=-77.10697 if index == 0 else -70,
            altitude_ft=12000 + index * 100, speed_kts=250, distance_nm=6 + index,
            aircraft_type='B738', registration='N123XY', bearing_deg=90,
            track_deg=45, vertical_rate_fpm=500, position_age_seconds=0,
            priority=index == 0, color=[255, 47, 61], icon='plane', logo=None, trail=[],
        ))
    return dict(updated_at=time.time(), flights=flights, detail_flights=[], tracked=len(flights),
                feed=dict(connected=True, message_age_seconds=0, mode='live', finished=False),
                screen=True, gathering=True, page_seconds=12,
                scene=dict(mode='list', visit=0),
                map=dict(latitude=38.85644, longitude=-77.18697, brightness=45,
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
  const scene=(mode,visit=0)=>{data.scene=mode==='map'?{mode,visit,zoom:5,radius_miles:50}:{mode,visit};render();};
  const click=(target,x=0,y=0)=>target.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:x,clientY:y}));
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
  check('lost capture resumes automatic paging',page===1&&selected()==='ABC000');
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
  check('all requested categories available',get('tabs').children.length===5);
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
  check('touch settings do not start aircraft lookups',lookups===1);
  document.body.dataset.testResults=JSON.stringify({checks,finished:true});
 }catch(error){document.body.dataset.testResults=JSON.stringify({checks,finished:true,error:String(error),stack:error.stack});}
},200);
</script>
'''


@unittest.skipUnless(shutil.which('chromium'), 'Chromium is optional for browser integration tests')
class ScreenBrowserTests(unittest.TestCase):
    def test_touch_selection_layout_and_lifecycle(self):
        self.run_probe(PROBE)

    def test_configuration_overlay_touch_edit_save_and_mode_changes(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'settings.yaml'
            control=ControlState(AppConfig(config=str(path)))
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
