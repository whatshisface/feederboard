/* North-up raster map and aircraft overlays. All coordinates use Web Mercator. */
'use strict';
window.FlightMap = (() => {
 const limit=85.05112878, tileSize=256;
 function world(latitude,longitude,z){
   const lat=Math.max(-limit,Math.min(limit,latitude))*Math.PI/180;
   const size=tileSize*2**z;
   return [(longitude+180)/360*size,(1-Math.asinh(Math.tan(lat))/Math.PI)/2*size];
 }
 function camera(latitude,longitude,radius,width,height){
   const lat=Math.max(-limit,Math.min(limit,latitude));
   const zoom=Math.max(0,Math.min(17,Math.log2(width*156543.033928*Math.cos(lat*Math.PI/180)/(2*radius*1609.344))));
   const z=Math.floor(zoom),scale=2**(zoom-z),center=world(lat,longitude,z);
   return {z,scale,center,width,height,worldSize:tileSize*2**z};
 }
 function point(latitude,longitude,view){
   const p=world(latitude,longitude,view.z);
   let dx=p[0]-view.center[0];dx=((dx+view.worldSize/2)%view.worldSize+view.worldSize)%view.worldSize-view.worldSize/2;
   return [view.width/2+dx*view.scale,view.height/2+(p[1]-view.center[1])*view.scale];
 }
 const plane=new Path2D('M0 -13 C-1.3 -13 -2 -10 -2 -6 L-2 -3 L-12 3 L-12 5 L-2 2 L-2 8 L-6 11 L-6 12 L0 10 L6 12 L6 11 L2 8 L2 2 L12 5 L12 3 L2 -3 L2 -6 C2 -10 1.3 -13 0 -13 Z');
 const helicopter=new Path2D('M-3 -6 Q0 -10 3 -6 L3 2 Q2 5 1.4 5 L1 11 L4 12 L4 13 L-4 13 L-4 12 L-1 11 L-1.4 5 Q-3 5 -3 2 Z M-11 -3 L11 -3 L11 -1 L-11 -1 Z M-2 -12 L0 -12 L2 8 L0 8 Z');
 let container,tiles,canvas,ctx,credit,view=null,lastKey='',nodes=new Map();
 function initialize(){
   container=document.getElementById('map-scene');tiles=document.getElementById('map-tiles');
   canvas=document.getElementById('map-overlay');ctx=canvas.getContext('2d');credit=document.getElementById('map-credit');
 }
 function updateTiles(next){
   const key=[next.z,next.scale,next.width,next.height,...next.center].join(':');
   if(key===lastKey)return;lastKey=key;
   const left=next.center[0]-next.width/2/next.scale,top=next.center[1]-next.height/2/next.scale;
   const right=left+next.width/next.scale,bottom=top+next.height/next.scale,needed=new Set(),count=2**next.z;
   for(let y=Math.max(0,Math.floor(top/256));y<=Math.min(count-1,Math.floor((bottom-.001)/256));y++){
     for(let x=Math.floor(left/256);x<=Math.floor((right-.001)/256);x++){
       const wrapped=((x%count)+count)%count,id=`${next.z}/${wrapped}/${y}`,nodeKey=`${id}/${x}`;needed.add(nodeKey);
       let node=nodes.get(nodeKey);
       if(!node){node=new Image();node.alt='';node.draggable=false;node.src=`/tiles/${id}.png`;nodes.set(nodeKey,node);tiles.append(node);
         node.onerror=()=>{node.dataset.failed=String(Date.now());};
       }
       node.style.width=(256*next.scale+.3)+'px';node.style.height=(256*next.scale+.3)+'px';
       node.style.left=((x*256-left)*next.scale)+'px';node.style.top=((y*256-top)*next.scale)+'px';
     }
   }
   for(const [id,node] of nodes){if(!needed.has(id)){node.remove();nodes.delete(id);}}
 }
 function strokeRunways(airports){
   ctx.lineCap='round';
   for(const airport of airports||[]){
     const center=point(airport.latitude,airport.longitude,view);
     if(center[0]<-50||center[0]>view.width+50||center[1]<-50||center[1]>view.height+50)continue;
     for(const runway of airport.runways){
       const a=point(...runway.low,view),b=point(...runway.high,view);
       ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.strokeStyle='#080b0e';ctx.lineWidth=6;ctx.stroke();
       ctx.strokeStyle='#e0e8e9';ctx.lineWidth=3;ctx.stroke();
     }
   }
 }
 function draw(snapshot,stale=false){
   if(!container)initialize();
   const config=snapshot.map,scene=snapshot.scene;
   if(!config||!scene?.radius_miles)return;
   const width=container.clientWidth,height=container.clientHeight;
   if(!width||!height)return;
   const ratio=Math.min(devicePixelRatio||1,2);
   if(canvas.width!==Math.round(width*ratio)||canvas.height!==Math.round(height*ratio)){
     canvas.width=Math.round(width*ratio);canvas.height=Math.round(height*ratio);
   }
   ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,width,height);
   view=camera(config.latitude,config.longitude,scene.radius_miles,width,height);
   tiles.style.filter=`grayscale(1) invert(1) brightness(${config.brightness/100})`;
   credit.textContent=config.attribution;updateTiles(view);
   // A failed tile is retried after a minute, never on every flight refresh.
   for(const node of nodes.values())if(node.dataset.failed&&Date.now()-Number(node.dataset.failed)>60000){delete node.dataset.failed;node.src=node.src;}
   strokeRunways(config.runways);
   const flights=stale?[]:snapshot.flights;
   if(config.details){
     for(const flight of flights){
       const trail=flight.trail||[];if(trail.length<2)continue;
       ctx.lineWidth=2.25;ctx.strokeStyle=`rgb(${flight.color.join(',')})`;ctx.globalAlpha=.55;
       let previous=null;
       for(let i=0;i<trail.length;i++){
         const p=point(...trail[i],view);
         if(previous&&Math.abs(p[0]-previous[0])<width){ctx.beginPath();ctx.moveTo(...previous);ctx.lineTo(...p);ctx.stroke();}
         previous=p;
       }
     }
     ctx.globalAlpha=1;
   }
   // Observer marker stays beneath aircraft; no compass, labels, or status text.
   ctx.beginPath();ctx.arc(width/2,height/2,4,0,Math.PI*2);ctx.fillStyle='#d3dadd';ctx.strokeStyle='#0c1014';ctx.lineWidth=2;ctx.fill();ctx.stroke();
   const iconScale=Math.max(.75,Math.min(1.2,width/1920));
   for(const flight of flights){
     if(!Number.isFinite(flight.latitude)||!Number.isFinite(flight.longitude))continue;
     const p=point(flight.latitude,flight.longitude,view);
     if(p[0]<-25||p[0]>width+25||p[1]<-25||p[1]>height+25)continue;
     ctx.save();ctx.translate(...p);ctx.rotate((flight.track_deg??0)*Math.PI/180);ctx.scale(iconScale,iconScale);
     ctx.globalAlpha=config.details?Math.max(.2,1-(flight.position_age_seconds||0)/config.position_stale_seconds):1;
     ctx.fillStyle=`rgb(${flight.color.join(',')})`;ctx.strokeStyle='#080b0f';ctx.lineWidth=2.5;ctx.lineJoin='round';
     const path=flight.icon==='helicopter'?helicopter:plane;ctx.stroke(path);ctx.fill(path);ctx.restore();
   }
 }
 function hide(){/* Tile nodes remain cached while the list is visible. */}
 return {draw,hide,world,camera,point};
})();
