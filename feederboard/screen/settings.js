/* Persistent touchscreen configuration overlay, independent of the scene carousel. */
'use strict';
window.FlightSettings=(()=>{
 const trigger=document.createElement('button');trigger.id='settings-trigger';trigger.type='button';
 trigger.setAttribute('aria-label','Show settings menu');trigger.setAttribute('aria-haspopup','dialog');
 trigger.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>';
 const overlay=document.createElement('section');overlay.id='settings-overlay';overlay.hidden=true;
 overlay.innerHTML=`<div id="settings-dialog" role="dialog" aria-modal="true" aria-labelledby="settings-title" tabindex="-1">
 <div class="settings-heading"><div><h2 id="settings-title">Configuration</h2><p>Changes apply to this board and are saved for next time.</p></div><button id="settings-close" type="button" aria-label="Close configuration">×</button></div>
 <nav id="settings-tabs" aria-label="Configuration categories"></nav>
 <form id="settings-form" novalidate><div id="settings-fields"></div>
 <section id="settings-wifi" aria-label="Wi-Fi" hidden>
 <div id="settings-wifi-networks" role="group" aria-label="Nearby Wi-Fi networks"></div>
 <div id="settings-wifi-credentials" class="settings-field" hidden>
 <label class="settings-label" for="settings-wifi-password">Wi-Fi password</label>
 <div class="settings-control">
 <input id="settings-wifi-password" type="password" inputmode="none" autocomplete="new-password" autocapitalize="none" spellcheck="false" maxlength="64">
 <button id="settings-wifi-password-toggle" type="button" aria-controls="settings-wifi-password">Show password</button>
 </div></div>
 </section></form>
 <div id="settings-keyboard" hidden aria-label="Touchscreen keyboard"></div>
 <div class="settings-footer">
 <p id="settings-status" role="status"></p><p id="settings-wifi-status" role="status" hidden></p>
 <div id="settings-actions"><button id="settings-reload" type="button">Reload</button><button id="settings-save" type="submit" form="settings-form">Save and apply</button></div>
 <div id="settings-wifi-actions" hidden><button id="settings-wifi-scan" type="button">Scan networks</button><button id="settings-wifi-connect" type="button">Connect</button></div>
 </div></div>`;
 document.body.append(trigger,overlay);
 const get=id=>document.getElementById('settings-'+id),dialog=get('dialog'),keyboard=get('keyboard');
 const password=get('wifi-password'),passwordToggle=get('wifi-password-toggle');
 const passwordField={label:'Wi-Fi password',type:'password'};
 let revealed=false,hideTimer=null,loaded=null,token='',tab='display',busy=false,editing=null,loadId=0;
 let networks=[],selectedNetwork=null,activeLocation=null;
 const fields=new Map();
 function status(message,error=false){get('status').textContent=message;get('status').classList.toggle('error',error);}
 function wifiStatus(message,error=false){
   const element=get('wifi-status');element.textContent=message;element.classList.toggle('error',error);
 }
 function reveal(){
   revealed=true;trigger.classList.add('revealed');trigger.setAttribute('aria-label','Open configuration');
   clearTimeout(hideTimer);hideTimer=setTimeout(conceal,8000);
 }
 function conceal(){revealed=false;trigger.classList.remove('revealed');trigger.setAttribute('aria-label','Show settings menu');}
 function blocks(event){return !overlay.hidden||overlay.contains(event.target)||trigger.contains(event.target);}
 function hideKeyboard(){editing=null;keyboard.hidden=true;keyboard.replaceChildren();}
 function setPasswordVisibility(visible){
   const {selectionStart,selectionEnd,selectionDirection}=password;
   password.type=visible?'text':'password';
   password.setSelectionRange(selectionStart,selectionEnd,selectionDirection);
   passwordToggle.textContent=visible?'Hide password':'Show password';
 }
 function clearPassword(){password.value='';setPasswordVisibility(false);}
 function setBusy(value){
   busy=value;get('save').disabled=value||!loaded;get('reload').disabled=value;
   get('close').disabled=value&&!!loaded;
   get('form').inert=value;
   get('wifi-scan').disabled=value;
   get('wifi-connect').disabled=value||!selectedNetwork||selectedNetwork.connected;
 }
 function selectTab(id){
   hideKeyboard();tab=id;
   for(const button of get('tabs').children){button.classList.toggle('active',button.dataset.tab===id);button.setAttribute('aria-pressed',String(button.dataset.tab===id));}
   for(const section of get('fields').children)section.hidden=section.dataset.tab!==id;
   const wifi=id==='wifi';
   for(const name of ['wifi','wifi-actions','wifi-status'])get(name).hidden=!wifi;
   for(const name of ['fields','actions','status'])get(name).hidden=wifi;
   if(!wifi)clearPassword();
   get('form').scrollTop=0;
 }
 function changed(){status('Unsaved changes');}
 function updateLocation(location){
   activeLocation=location;
   const element=get('location-status');
   if(!element)return;
   element.hidden=!location;
   if(!location)return;
   if(location.source==='gps'){
     element.textContent='GPS fix · '+location.latitude.toFixed(5)+', '+location.longitude.toFixed(5);
   }else{
     element.textContent=location.automatic?'Waiting for GPS · using saved coordinates':'Using manual coordinates';
   }
 }
 function buildForm(snapshot){
   fields.clear();get('tabs').replaceChildren();get('fields').replaceChildren();hideKeyboard();
   for(const group of snapshot.groups){
     const button=document.createElement('button');button.type='button';button.textContent=group.label;button.dataset.tab=group.id;
     button.addEventListener('click',()=>selectTab(group.id));get('tabs').append(button);
     const section=document.createElement('section');section.className='settings-group';section.dataset.tab=group.id;
     section.setAttribute('aria-label',group.label);
     for(const field of group.fields){
       const label=document.createElement('label');label.className='settings-field';
       const caption=document.createElement('span');caption.className='settings-label';caption.textContent=field.label;
       label.append(caption);
       const value=snapshot.config[field.key];let input;
       if(field.type==='select'){
         input=document.createElement('select');
         for(const [value,name] of field.options){const option=document.createElement('option');option.value=value;option.textContent=name;input.append(option);}
         input.value=value;input.addEventListener('focus',hideKeyboard);
       }else{
         input=document.createElement('input');input.type=field.type==='bool'?'checkbox':'text';
         if(field.type==='bool'){input.checked=value;label.classList.add('settings-toggle');input.addEventListener('focus',hideKeyboard);}
         else{
           input.value=Array.isArray(value)?value.join(', '):(value??'');
           input.inputMode='none';input.autocomplete='off';input.spellcheck=false;
           if(field.optional)input.placeholder='No limit';
           input.addEventListener('focus',()=>showKeyboard(input,field));
           input.addEventListener('click',()=>{if(editing!==input)showKeyboard(input,field);});
         }
       }
       input.id='setting-'+field.key;input.name=field.key;input.addEventListener('input',changed);input.addEventListener('change',changed);
       const control=document.createElement('div');control.className='settings-control';control.append(input);
       if(field.unit){const unit=document.createElement('span');unit.textContent=field.unit;control.append(unit);}
       label.append(control);
       if(field.help){const help=document.createElement('small');help.id=input.id+'-help';help.textContent=field.help;input.setAttribute('aria-describedby',help.id);label.append(help);}
       fields.set(field.key,{input,field,group:group.id});section.append(label);
     }
     if(group.id==='location'){
       const locationStatus=document.createElement('p');locationStatus.id='settings-location-status';
       section.append(locationStatus);
     }
     get('fields').append(section);
   }
   updateLocation(activeLocation);
   const wifiButton=document.createElement('button');wifiButton.type='button';wifiButton.textContent='Wi-Fi';wifiButton.dataset.tab='wifi';
   wifiButton.addEventListener('click',()=>selectTab('wifi'));get('tabs').append(wifiButton);
   selectTab(tab==='wifi'||snapshot.groups.some(group=>group.id===tab)?tab:snapshot.groups[0].id);
 }
 async function load(){
   const id=++loadId;hideKeyboard();setBusy(true);status('Loading settings…');
   try{
     const response=await fetch('/api/settings',{cache:'no-store',signal:AbortSignal.timeout(8000)});
     if(!response.ok)throw new Error('Unable to load settings. Tap Reload to try again.');
     const snapshot=await response.json();if(id!==loadId||overlay.hidden)return;
     token=response.headers.get('X-Feederboard-Token')||token;loaded=snapshot;buildForm(snapshot);status('');
   }catch(error){if(id===loadId&&!overlay.hidden)status(error.message,true);}
   finally{if(id===loadId)setBusy(false);}
 }
 function open(){
   clearTimeout(hideTimer);conceal();overlay.hidden=false;trigger.hidden=true;
   for(const id of ['board','map-scene','flight-detail']){const element=document.getElementById(id);if(element)element.inert=true;}
   dispatchEvent(new Event('configuration-open'));dialog.focus();load();
 }
 function close(){
   if(busy&&loaded)return; // A save must finish before the editor can be discarded.
   ++loadId;overlay.hidden=true;trigger.hidden=false;hideKeyboard();loaded=null;fields.clear();get('fields').replaceChildren();get('tabs').replaceChildren();
   get('wifi').hidden=true;get('wifi-status').hidden=true;get('wifi-actions').hidden=true;get('status').hidden=false;get('actions').hidden=false;
   networks=[];selectedNetwork=null;clearPassword();renderNetworks();wifiStatus('');
   for(const id of ['board','map-scene','flight-detail']){const element=document.getElementById(id);if(element)element.inert=false;}
   reveal();trigger.focus({preventScroll:true});
 }
 function collect(){
   const values={};
   for(const [key,{input,field,group}] of fields){
     let value=input.value.trim();
     if(field.type==='bool')value=input.checked;
     else if(field.type==='number'){
       if(!value&&field.optional)value=null;
       else if(!value||!Number.isFinite(Number(value))||(field.step===1&&!Number.isInteger(Number(value)))){
         selectTab(group);input.focus();throw new Error(field.label+' must be '+(field.step===1?'a whole number.':'a number.'));
       }else value=Number(value);
     }else if(field.type==='list'){
       value=value.split(',').map(item=>item.trim());
       if(value.some(item=>!item||!Number.isFinite(Number(item))||Number(item)<=0)){selectTab(group);input.focus();throw new Error(field.label+' must contain positive numbers separated by commas.');}
       value=value.map(Number);
     }else if(key==='priority_flights')value=value.split(',').map(item=>item.trim().toUpperCase().replaceAll(' ','')).filter(Boolean);
     if(JSON.stringify(value)!==JSON.stringify(loaded.config[key]))values[key]=value;
   }
   return values;
 }
 async function save(event){
   event.preventDefault();if(busy||!loaded||tab==='wifi')return;
   let values;try{values=collect();}catch(error){status(error.message,true);return;}
   if(!Object.keys(values).length){status('No changes to save.');return;}
   hideKeyboard();setBusy(true);status('Saving…');
   try{
     const response=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Feederboard-Token':token},
       body:JSON.stringify({config:values,revision:loaded.revision,instance:loaded.instance}),signal:AbortSignal.timeout(10000)});
     if(response.status===403)throw new Error('Session changed; reload settings before saving.');
     const snapshot=await response.json();
     if(!response.ok)throw new Error(snapshot.error||'Unable to save settings.');
     loaded=snapshot;buildForm(snapshot);status('Saved and applied.');
   }catch(error){status(error.name==='TimeoutError'?'Save response timed out. Reload to check the saved settings.':error.message,true);}
   finally{setBusy(false);}
 }
 function renderNetworks(){
   const list=get('wifi-networks');list.replaceChildren();
   for(const network of networks){
     const button=document.createElement('button');button.type='button';
     button.disabled=!network.supported;
     button.setAttribute('aria-pressed',String(network===selectedNetwork));
     const name=document.createElement('bdi');name.textContent=network.name;
     const details=document.createElement('span');
     details.textContent=[network.connected?'Connected':network.saved?'Saved':'',network.security,network.signal+'% signal'].filter(Boolean).join(' · ');
     button.append(name,details);
     button.addEventListener('click',()=>{
       hideKeyboard();clearPassword();selectedNetwork=network;
       for(const row of list.children)row.setAttribute('aria-pressed',String(row===button));
       updateWifiCredentials();wifiStatus('');setBusy(false);
       if(network.password_required&&!network.connected&&!network.saved)password.focus();
     });
     list.append(button);
   }
   updateWifiCredentials();
 }
 function updateWifiCredentials(){
   get('wifi-credentials').hidden=!selectedNetwork?.password_required||selectedNetwork.connected;
   password.placeholder=selectedNetwork?.saved?'Leave blank to use saved password':'';
 }
 async function updateWifi(action){
   if(busy||!loaded||tab!=='wifi')return;
   const connecting=action==='connect';
   const network=selectedNetwork;
   if(connecting&&(!network||network.connected))return;
   if(connecting&&network.password_required&&!network.saved&&!password.value){
     wifiStatus('Enter the Wi-Fi password.',true);password.focus();return;
   }
   const request=connecting?{id:network.id,password:password.value}:{};
   clearPassword();
   if(!connecting){networks=[];selectedNetwork=null;renderNetworks();}
   hideKeyboard();setBusy(true);
   wifiStatus(connecting?'Connecting to '+network.name+'…':'Scanning for Wi-Fi networks…');
   try{
     const response=await fetch('/api/wifi/'+action,{method:'POST',
       headers:{'Content-Type':'application/json','X-Feederboard-Token':token},
       body:JSON.stringify(request),signal:AbortSignal.timeout(60000)});
     if(response.status===403)throw new Error('Session changed. Close and reopen configuration.');
     const result=await response.json();
     if(!response.ok)throw new Error(result.error||'Wi-Fi operation failed.');
     networks=result.networks;selectedNetwork=networks.find(item=>item.id===network?.id)||null;
     renderNetworks();
     wifiStatus(connecting?'Connected to '+network.name+'.':networks.length?'Select a Wi-Fi network.':'No Wi-Fi networks found.');
   }catch(error){
     wifiStatus(error.name==='TimeoutError'?'Wi-Fi operation timed out. Scan again to check the connection.':error.message,true);
   }finally{
     setBusy(false);
     if(tab==='wifi')get('wifi-scan').focus();
   }
 }
 function showKeyboard(input,field,layout='lower'){
   editing=input;keyboard.hidden=false;keyboard.replaceChildren();
   const heading=document.createElement('div');heading.className='keyboard-heading';heading.textContent=field.label;keyboard.append(heading);
   const isPassword=field.type==='password';
   let rows=field.type==='text'||isPassword?['1234567890','QWERTYUIOP','ASDFGHJKL','ZXCVBNM']:['1234567890',field.type==='time'?':':field.type==='list'?'.-,':'.-'];
   if(isPassword&&layout==='lower')rows=rows.map(row=>row.toLowerCase());
   if(isPassword&&layout==='symbols')rows=['!@#$%^&*()','-_=+[]{}',';:\'",.<>/?','`~\\|'];
   function key(label,action){
     const button=document.createElement('button');button.type='button';button.textContent=label;
     button.addEventListener('pointerdown',event=>event.preventDefault());button.addEventListener('click',()=>{
       if(!editing)return;const target=editing,start=target.selectionStart??target.value.length,end=target.selectionEnd??start;
       action(target,start,end);if(editing){target.dispatchEvent(new Event('input',{bubbles:true}));}
     });return button;
   }
   for(const characters of rows){
     const row=document.createElement('div');row.className='keyboard-row';
     for(const character of characters)row.append(key(character,(target,start,end)=>target.setRangeText(character,start,end,'end')));
     keyboard.append(row);
   }
   const actions=document.createElement('div');actions.className='keyboard-row keyboard-actions';
   if(field.type==='text')actions.append(key(',',(target,start,end)=>target.setRangeText(', ',start,end,'end')));
   if(isPassword)actions.append(
     key(layout==='upper'?'abc':'ABC',()=>showKeyboard(input,field,layout==='upper'?'lower':'upper')),
     key(layout==='symbols'?'abc':'!#?',()=>showKeyboard(input,field,layout==='symbols'?'lower':'symbols')),
     key('Space',(target,start,end)=>target.setRangeText(' ',start,end,'end')));
   actions.append(key('←',(target,start)=>target.setSelectionRange(Math.max(0,start-1),Math.max(0,start-1))),
     key('→',(target,start,end)=>target.setSelectionRange(Math.min(target.value.length,end+1),Math.min(target.value.length,end+1))),
     key('⌫',(target,start,end)=>target.setRangeText('',start===end?Math.max(0,start-1):start,end,'end')),
     key('Clear',target=>{target.value='';}),key('Done',()=>{hideKeyboard();get(isPassword?'wifi-connect':'save').focus();}));
   keyboard.append(actions);input.scrollIntoView({block:'nearest'});
 }
 trigger.addEventListener('click',()=>revealed?open():reveal());
 get('close').addEventListener('click',close);get('reload').addEventListener('click',load);get('form').addEventListener('submit',save);
 get('wifi-scan').addEventListener('click',()=>updateWifi('scan'));
 get('wifi-connect').addEventListener('click',()=>updateWifi('connect'));
 passwordToggle.addEventListener('pointerdown',event=>{if(document.activeElement===password)event.preventDefault();});
 passwordToggle.addEventListener('click',()=>setPasswordVisibility(password.type==='password'));
 password.addEventListener('focus',()=>showKeyboard(password,passwordField));
 password.addEventListener('click',()=>{if(editing!==password)showKeyboard(password,passwordField);});
 password.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();updateWifi('connect');}});
 overlay.addEventListener('keydown',event=>{
   if(event.key==='Escape'){event.preventDefault();if(!keyboard.hidden)hideKeyboard();else close();return;}
   if(event.key!=='Tab')return;
   const focusable=[...dialog.querySelectorAll('button,input,select,[tabindex]')].filter(element=>!element.disabled&&element.getClientRects().length&&!element.closest('[inert]'));
   const first=focusable[0],last=focusable[focusable.length-1];
   if(event.shiftKey&&(document.activeElement===first||document.activeElement===dialog)){event.preventDefault();last?.focus();}
   else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}
 });
 return {blocks,isOpen:()=>!overlay.hidden,updateLocation};
})();
