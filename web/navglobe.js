/* Apex Dash NAV - 3D globe view for the planet map (Kindle Fire / Silk, iPad, desktop).
   Orthographic projection drawn on a plain 2D canvas: no WebGL, no libraries.
   The equirectangular terrain map (lon -180..180 left->right, lat +90..-90 top->bottom) is downsampled once
   per body; per-pixel lat/lon lookups are cached per view tilt so spinning east/west is just an index shift.
   The textured globe is re-rendered only when the view changes (drag, pinch, re-center); otherwise the cached
   frame is reused and only the markers are redrawn. */
(function(root){
"use strict";
var D2R=Math.PI/180, R2D=180/Math.PI, LS_KEY="apexNavGlobe", IDLE_MS=10000;
var G={on:false, lat0:0, lon0:0, zoom:1, userAt:0, fixKey:"", centered:false, body:null,
  tex:null, texSrc:null, geom:null, frame:null, frameKey:"", hooks:{}, canvas:null, btn:null,
  drag:null, eatUntil:0, lastTap:null, hiq:0, raf:0, last:null, view:null,
  stats:{renders:0, totalMs:0, maxMs:0, lastMs:0, geomBuilds:0, lastPx:0}};
try{ G.on=root.localStorage.getItem(LS_KEY)==="1"; }catch(e){}

function now(){ return Date.now(); }
function clamp(v,a,b){ return v<a?a:(v>b?b:v); }
function wrapLon(l){ l=((l+180)%360+360)%360-180; return l; }
function lowEnd(){
  var n=root.navigator||{}, ua=n.userAgent||"";
  return /Silk|KF[A-Z]{2,}|Kindle/i.test(ua) || (n.hardwareConcurrency&&n.hardwareConcurrency<=4) || (n.deviceMemory&&n.deviceMemory<=2);
}
function query(name){ try{ var m=new RegExp("[?&]"+name+"=([^&]+)").exec(root.location.search); return m?decodeURIComponent(m[1]):null; }catch(e){ return null; } }
function texWidth(){ var q=+query("globetex"); if(q>=256) return Math.min(4096,q); return lowEnd()?1024:2048; }
/* pixel budgets for the textured disc (buffer pixels): idle = sharp, drag = fast */
function budget(dragging){ var le=lowEnd(); return dragging?(le?45000:80000):(le?160000:320000); }

/* ---------------------------------------------------------------- math (pure, unit-tested) */
/* forward orthographic: returns [x, y, cosc] with x right, y DOWN, in units of the globe radius; cosc<=0 = far side */
function project(lat, lon, lat0, lon0){
  var la=lat*D2R, dl=(lon-lon0)*D2R, cl=Math.cos(la), sl=Math.sin(la), s0=Math.sin(lat0*D2R), c0=Math.cos(lat0*D2R), cd=Math.cos(dl);
  return [cl*Math.sin(dl), -(c0*sl-s0*cl*cd), s0*sl+c0*cl*cd];
}
/* inverse: x right, y DOWN (radius units) -> [lat, lon] or null off the disc */
function unproject(x, y, lat0, lon0){
  var yn=-y, r2=x*x+yn*yn; if(r2>1) return null;
  var z=Math.sqrt(1-r2), s0=Math.sin(lat0*D2R), c0=Math.cos(lat0*D2R);
  var lat=Math.asin(clamp(yn*c0+z*s0,-1,1))*R2D, dl=Math.atan2(x, z*c0-yn*s0)*R2D;
  return [lat, wrapLon(lon0+dl)];
}
/* per-pixel cache, stage 1 (depends only on buffer size, centre and radius): buffer offsets, view-space x/y/z
   and a light + limb shade. W x H buffer, globe centre (cx,cy), radius r, all in buffer px. */
function baseGeom(W, H, cx, cy, r){
  var x0=Math.max(0,Math.floor(cx-r)), x1=Math.min(W,Math.ceil(cx+r)), y0=Math.max(0,Math.floor(cy-r)), y1=Math.min(H,Math.ceil(cy+r));
  var cap=Math.max(0,(x1-x0)*(y1-y0));
  var off=new Int32Array(cap), X=new Float32Array(cap), Y=new Float32Array(cap), Z=new Float32Array(cap), sh=new Float32Array(cap), n=0, inv=1/r;
  var Lx=-0.38, Ly=0.42, Lz=0.82; /* key light from upper-left, towards the viewer */
  for(var py=y0; py<y1; py++){
    var yn=-(py+0.5-cy)*inv, yy=yn*yn; if(yy>1) continue;
    for(var px=x0; px<x1; px++){
      var xn=(px+0.5-cx)*inv, r2=xn*xn+yy; if(r2>1) continue;
      var z=Math.sqrt(1-r2), d=xn*Lx+yn*Ly+z*Lz; if(d<0) d=0;
      off[n]=py*W+px; X[n]=xn; Y[n]=yn; Z[n]=z; sh[n]=0.28+0.52*d+0.27*Math.sqrt(z); n++;
    }
  }
  return {W:W,H:H,n:n,off:off,X:X,Y:Y,Z:Z,sh:sh};
}
/* stage 2 (depends on the view tilt lat0): texture row offset and longitude offset (texture columns) per pixel */
function tiltGeom(b, lat0, tw, th){
  var n=b.n, X=b.X, Y=b.Y, Z=b.Z, row=(b.row&&b.row.length>=n)?b.row:new Int32Array(n), dl=(b.dl&&b.dl.length>=n)?b.dl:new Float32Array(n);
  var s0=Math.sin(lat0*D2R), c0=Math.cos(lat0*D2R), colPerRad=tw/(2*Math.PI), rowPerRad=th/Math.PI, half=Math.PI/2, asin=Math.asin, atan2=Math.atan2;
  for(var i=0;i<n;i++){
    var yn=Y[i], z=Z[i], s=yn*c0+z*s0; if(s>1) s=1; else if(s<-1) s=-1;
    var v=((half-asin(s))*rowPerRad)|0; if(v>=th) v=th-1;
    row[i]=v*tw; dl[i]=atan2(X[i], z*c0-yn*s0)*colPerRad;
  }
  b.row=row; b.dl=dl; b.tw=tw; b.th=th; b.lat0=lat0; return b;
}
function buildGeom(W, H, cx, cy, r, lat0, tw, th){ return tiltGeom(baseGeom(W,H,cx,cy,r), lat0, tw, th); }
/* fill an RGBA buffer from the tinted texture; lon0 only shifts the column index */
function renderTex(geom, tex, out, lon0){
  var tw=geom.tw, n=geom.n, off=geom.off, row=geom.row, dl=geom.dl, sh=geom.sh;
  var shift=(wrapLon(lon0)+180)/360*tw+tw;
  for(var i=0;i<n;i++){
    var u=(dl[i]+shift)|0; if(u>=tw){ u-=tw; if(u>=tw) u-=tw; }
    var t=(row[i]+u)<<2, o=off[i]<<2, s=sh[i];
    out[o]=tex[t]*s; out[o+1]=tex[t+1]*s; out[o+2]=tex[t+2]*s; out[o+3]=255;
  }
}

/* ---------------------------------------------------------------- texture */
function prepTex(src){
  if(G.texSrc===src && G.tex) return G.tex;
  var sw=src.naturalWidth||src.width, shh=src.naturalHeight||src.height; if(!sw||!shh) return null;
  var tw=Math.min(texWidth(), sw), th=Math.max(2,Math.round(tw/2));
  try{
    var cv=root.document.createElement("canvas"); cv.width=tw; cv.height=th;
    var cx=cv.getContext("2d"); cx.drawImage(src,0,0,tw,th);
    var d=cx.getImageData(0,0,tw,th).data, px=new Uint8ClampedArray(d.length);
    /* same tint as the flat map (55% terrain over #040a12 + 37% dark veil), a touch brighter for the lit globe */
    var k=0.46, br=4*(1-k), bg=10*(1-k), bb=18*(1-k);
    for(var i=0;i<d.length;i+=4){ px[i]=d[i]*k+br; px[i+1]=d[i+1]*k+bg; px[i+2]=d[i+2]*k+bb; px[i+3]=255; }
    G.tex={w:tw,h:th,px:px,id:(G.stats.texId=(G.stats.texId||0)+1)}; G.texSrc=src; G.geom=null; G.frameKey="";
  }catch(e){ G.tex=null; G.texSrc=src; }
  return G.tex;
}

/* ---------------------------------------------------------------- view helpers */
function centerOn(lat, lon){ G.lat0=clamp(lat,-85,85); G.lon0=wrapLon(lon); }
function redraw(){ if(G.hooks.redraw) G.hooks.redraw(); }
function redrawSoon(){
  if(G.raf) return;
  var f=root.requestAnimationFrame||function(cb){ return root.setTimeout(cb,16); };
  G.raf=f(function(){ G.raf=0; redraw(); });
}
function scheduleSharp(){ if(G.hiq) root.clearTimeout(G.hiq); G.hiq=root.setTimeout(function(){ G.hiq=0; redraw(); },140); }
function T(key, def){ return G.hooks.tr?G.hooks.tr(key,def):def; }
function recenter(){
  var L=G.last; if(L&&L.ship){ centerOn(L.slat,L.slon); } else if(L&&L.dest){ centerOn(L.dlat,L.dlon); }
  G.userAt=0; redraw();
}
function zoomBy(f){ G.zoom=clamp(G.zoom*f,1,24); G.userAt=now(); }

/* ---------------------------------------------------------------- input */
function bind(c){
  if(!c||G.canvas===c) return; G.canvas=c;
  var par=c.parentNode;
  if(par&&root.document){
    var b=root.document.createElement("button"); b.id="navGlobeCtr"; b.type="button";
    b.style.cssText="position:absolute;right:8px;top:42px;z-index:3;display:none;min-height:34px;padding:2px 12px;font-size:13px;font-weight:800;letter-spacing:.05em;background:rgba(6,18,32,.86);color:#9feeff;border:1px solid #28e0ff";
    b.onclick=function(e){ if(e&&e.stopPropagation) e.stopPropagation(); recenter(); };
    par.appendChild(b); G.btn=b;
  }
  function active(){ return !!G.view; }
  function startDrag(x,y){ G.drag={x:x,y:y,sx:x,sy:y,moved:false,pinch:null}; }
  function moveDrag(x,y){
    var d=G.drag; if(!d) return;
    var dx=x-d.x, dy=y-d.y; d.x=x; d.y=y;
    if(!d.moved && Math.abs(x-d.sx)+Math.abs(y-d.sy)<7) return;
    d.moved=true; G.dragging=true;
    var rc=(G.view&&G.view.rc)||200, k=R2D/rc;
    G.lon0=wrapLon(G.lon0-dx*k/Math.max(0.35,Math.cos(G.lat0*D2R)));
    G.lat0=clamp(G.lat0+dy*k,-85,85);
    G.userAt=now(); redrawSoon();
  }
  function endDrag(){
    var d=G.drag; G.drag=null;
    if(d&&d.moved){ G.eatUntil=now()+400; G.dragging=false; scheduleSharp(); }
    G.dragging=false;
    return d;
  }
  function rel(t){ var r=c.getBoundingClientRect(); return [t.clientX-r.left, t.clientY-r.top]; }
  function tdist(ts){ return Math.hypot(ts[0].clientX-ts[1].clientX, ts[0].clientY-ts[1].clientY); }
  var opt={passive:false};
  c.addEventListener("touchstart", function(e){
    if(!active()) return; var ts=e.touches;
    if(ts.length===1){ var p=rel(ts[0]); startDrag(p[0],p[1]); }
    else if(ts.length===2){ G.drag={x:0,y:0,sx:0,sy:0,moved:true,pinch:{d0:tdist(ts)||1,z0:G.zoom}}; G.dragging=true; e.preventDefault(); }
  }, opt);
  c.addEventListener("touchmove", function(e){
    if(!active()||!G.drag) return; var ts=e.touches;
    if(G.drag.pinch&&ts.length>=2){ G.zoom=clamp(G.drag.pinch.z0*tdist(ts)/G.drag.pinch.d0,1,24); G.userAt=now(); redrawSoon(); e.preventDefault(); return; }
    if(ts.length===1&&!G.drag.pinch){ var p=rel(ts[0]); moveDrag(p[0],p[1]); if(G.drag&&G.drag.moved) e.preventDefault(); }
  }, opt);
  c.addEventListener("touchend", function(e){
    if(!active()) return;
    if(e.touches.length>0){ if(G.drag&&G.drag.pinch) return; }
    var d=endDrag();
    if(d&&!d.moved&&!d.pinch){ /* tap: double-tap re-centers on you */
      var t=now(), L=G.lastTap;
      if(L&&t-L.t<350&&Math.abs(L.x-d.sx)+Math.abs(L.y-d.sy)<40){ G.lastTap=null; recenter(); e.preventDefault(); }
      else G.lastTap={t:t,x:d.sx,y:d.sy};
    }
  }, opt);
  c.addEventListener("touchcancel", function(){ endDrag(); }, opt);
  c.addEventListener("mousedown", function(e){ if(!active()||e.button!==0) return; var p=rel(e); startDrag(p[0],p[1]); });
  root.addEventListener("mousemove", function(e){ if(G.drag&&!G.drag.pinch&&G.canvas){ var p=rel(e); moveDrag(p[0],p[1]); } });
  root.addEventListener("mouseup", function(){ if(G.drag&&!G.drag.pinch) endDrag(); });
  c.addEventListener("dblclick", function(e){ if(!active()) return; e.preventDefault(); recenter(); });
  c.addEventListener("wheel", function(e){ if(!active()) return; e.preventDefault(); zoomBy(Math.exp(-(e.deltaY||0)*0.0015)); G.dragging=true; redrawSoon(); scheduleSharp(); G.dragging=false; }, opt);
}

/* ---------------------------------------------------------------- drawing */
function polyline(x, pts){ /* pts: [sx,sy,visible]; draws only front-side runs */
  var open=false;
  for(var i=0;i<pts.length;i++){ var p=pts[i];
    if(p[2]>0){ if(!open){ x.moveTo(p[0],p[1]); open=true; } else x.lineTo(p[0],p[1]); }
    else open=false; }
}
function slerpPts(la1,lo1,la2,lo2,n){
  var a=[Math.cos(la1*D2R)*Math.cos(lo1*D2R), Math.cos(la1*D2R)*Math.sin(lo1*D2R), Math.sin(la1*D2R)];
  var b=[Math.cos(la2*D2R)*Math.cos(lo2*D2R), Math.cos(la2*D2R)*Math.sin(lo2*D2R), Math.sin(la2*D2R)];
  var dot=clamp(a[0]*b[0]+a[1]*b[1]+a[2]*b[2],-1,1), w=Math.acos(dot), out=[];
  for(var i=0;i<=n;i++){ var t=i/n, p;
    if(w<1e-6) p=a; else { var s=Math.sin(w), k1=Math.sin((1-t)*w)/s, k2=Math.sin(t*w)/s; p=[a[0]*k1+b[0]*k2, a[1]*k1+b[1]*k2, a[2]*k1+b[2]*k2]; }
    out.push([Math.asin(clamp(p[2],-1,1))*R2D, Math.atan2(p[1],p[0])*R2D]); }
  return out;
}

/* o = {box:[ax,ay,aw,ah], ship, slat, slon, dest, dlat, dlon, destName, hdg, terr, body, pois, trail,
        drawPois, drawMission, drawTarget, drawShip} - the draw helpers are the flat map's own */
function draw(x, o){
  var t0=(root.performance&&root.performance.now)?root.performance.now():now();
  var ax=o.box[0], ay=o.box[1], aw=o.box[2], ah=o.box[3];
  if(o.body!==G.body){ G.body=o.body; G.centered=false; }
  /* auto-center: first open, and on every new fix unless the user spun the globe in the last 10 s */
  var fk=o.ship?o.slat.toFixed(4)+","+o.slon.toFixed(4):"";
  if(!G.centered){ if(o.ship) centerOn(o.slat,o.slon); else if(o.dest) centerOn(o.dlat,o.dlon); G.centered=true; G.fixKey=fk; }
  else if(fk&&fk!==G.fixKey){ G.fixKey=fk; if(now()-G.userAt>IDLE_MS&&!G.drag) centerOn(o.slat,o.slon); }
  var rc=Math.min(aw,ah)/2*0.9*G.zoom, cx=ax+aw/2, cy=ay+ah/2;
  G.view={rc:rc,cx:cx,cy:cy}; G.last=o;
  x.save(); x.beginPath(); x.rect(ax,ay,aw,ah); x.clip();
  /* outer atmosphere glow */
  if(rc<Math.max(aw,ah)){
    var gl=x.createRadialGradient(cx,cy,rc*0.96,cx,cy,rc*1.10);
    gl.addColorStop(0,"rgba(40,224,255,0.30)"); gl.addColorStop(1,"rgba(40,224,255,0)");
    x.fillStyle=gl; x.beginPath(); x.arc(cx,cy,rc*1.10,0,Math.PI*2); x.fill();
  }
  var tex=o.terr?prepTex(o.terr):null, rendered=false;
  if(tex){
    /* textured disc: buffer = visible part of the globe's bounding box, at a resolution fitting the pixel budget */
    var bx0=Math.max(ax,cx-rc), by0=Math.max(ay,cy-rc), bx1=Math.min(ax+aw,cx+rc), by1=Math.min(ay+ah,cy+rc);
    var bw=bx1-bx0, bh=by1-by0;
    if(bw>1&&bh>1){
      var dpr=root.devicePixelRatio||1, q=Math.min(dpr, Math.sqrt(budget(G.dragging)/(bw*bh)));
      q=Math.max(0.2,Math.round(q*20)/20);
      var W=Math.max(1,Math.round(bw*q)), H=Math.max(1,Math.round(bh*q));
      var gcx=(cx-bx0)*q, gcy=(cy-by0)*q, gr=rc*q;
      var bk=[W,H,gcx.toFixed(2),gcy.toFixed(2),gr.toFixed(2)].join("|"), gk=bk+"|"+G.lat0.toFixed(4)+"|"+tex.id;
      var fkey=gk+"|"+G.lon0.toFixed(4);
      var pv=G.pinchPrev;
      if(G.drag&&G.drag.pinch&&pv&&G.frame&&G.zoom>=pv.zoom&&fkey!==G.frameKey){
        /* pinching in: stretch the last sharp frame (cheap); the real render follows when the fingers lift */
        var sc=rc/pv.rc;
        x.save(); x.beginPath(); x.arc(cx,cy,rc,0,Math.PI*2); x.clip();
        x.drawImage(G.frame, cx+(pv.bx0-pv.cx)*sc, cy+(pv.by0-pv.cy)*sc, pv.bw*sc, pv.bh*sc); x.restore();
        bw=0;
      }
    }
    if(bw>1&&bh>1){
      if(fkey!==G.frameKey||!G.frame){
        if(!G.geom||G.geom.bk!==bk){ G.geom=baseGeom(W,H,gcx,gcy,gr); G.geom.bk=bk; G.stats.baseBuilds=(G.stats.baseBuilds||0)+1; }
        if(G.geom.key!==gk){ tiltGeom(G.geom,G.lat0,tex.w,tex.h); G.geom.key=gk; G.stats.geomBuilds++; }
        if(!G.frame) G.frame=root.document.createElement("canvas");
        if(G.frame.width!==W||G.frame.height!==H){ G.frame.width=W; G.frame.height=H; G.img=null; }
        var fx=G.frame.getContext("2d");
        if(!G.img||G.img.width!==W||G.img.height!==H) G.img=fx.createImageData(W,H);
        var data=G.img.data;
        if(data.fill) data.fill(0); else for(var z=0;z<data.length;z++) data[z]=0;
        renderTex(G.geom, tex.px, data, G.lon0);
        fx.putImageData(G.img,0,0);
        G.frameKey=fkey; rendered=true; G.stats.lastPx=G.geom.n;
        G.pinchPrev={zoom:G.zoom,rc:rc,cx:cx,cy:cy,bx0:bx0,by0:by0,bw:bw,bh:bh};
      }
      x.save(); x.beginPath(); x.arc(cx,cy,rc,0,Math.PI*2); x.clip();
      x.drawImage(G.frame, bx0, by0, bw, bh); x.restore();
    }
  } else {
    /* no terrain map for this body: shaded plain sphere */
    var sg=x.createRadialGradient(cx-rc*0.35,cy-rc*0.4,rc*0.05,cx,cy,rc);
    sg.addColorStop(0,"#1d4a6a"); sg.addColorStop(0.7,"#0b2238"); sg.addColorStop(1,"#050f1c");
    x.fillStyle=sg; x.beginPath(); x.arc(cx,cy,rc,0,Math.PI*2); x.fill();
  }
  var P=function(lat,lon){ var p=project(lat,lon,G.lat0,G.lon0); return [cx+p[0]*rc, cy+p[1]*rc, p[2]]; };
  var XY=function(lat,lon){ var p=P(lat,lon); return p[2]>0.02?[p[0],p[1]]:[-1e6,-1e6]; };
  /* graticule every 30 degrees */
  x.lineWidth=1; x.strokeStyle="rgba(127,212,255,0.16)"; x.beginPath();
  var g, s, pts;
  for(g=-150; g<=180; g+=30){ pts=[]; for(s=-90; s<=90; s+=4) pts.push(P(s,g)); polyline(x,pts); }
  for(g=-60; g<=60; g+=30){ pts=[]; for(s=-180; s<=180; s+=4) pts.push(P(g,s)); polyline(x,pts); }
  x.stroke();
  x.strokeStyle="rgba(127,212,255,0.32)"; x.beginPath(); pts=[]; for(s=-180;s<=180;s+=3) pts.push(P(0,s)); polyline(x,pts); x.stroke();
  /* rim */
  x.strokeStyle="rgba(40,224,255,0.75)"; x.lineWidth=1.6; x.beginPath(); x.arc(cx,cy,rc,0,Math.PI*2); x.stroke();
  /* breadcrumb trail */
  var tr=o.trail||[], tp=[];
  for(var i=0;i<tr.length;i++){ var q2=tr[i]; if(q2&&q2.length>=2&&isFinite(+q2[0])&&isFinite(+q2[1])) tp.push(P(+q2[0],+q2[1])); }
  if(tp.length>1){ x.lineCap="round";
    for(i=1;i<tp.length;i++){ if(tp[i][2]<=0||tp[i-1][2]<=0) continue; var al=(35+200*i/(tp.length-1))/255;
      x.strokeStyle="rgba(40,224,255,"+al.toFixed(3)+")"; x.lineWidth=1.4+1.4*i/(tp.length-1);
      x.beginPath(); x.moveTo(tp[i-1][0],tp[i-1][1]); x.lineTo(tp[i][0],tp[i][1]); x.stroke(); }
    x.lineCap="butt"; }
  /* route: great-circle arc ship -> target */
  if(o.ship&&o.dest){
    var arc=slerpPts(o.slat,o.slon,o.dlat,o.dlon,64), ap=[];
    for(i=0;i<arc.length;i++) ap.push(P(arc[i][0],arc[i][1]));
    x.strokeStyle="#ffb62e"; x.lineWidth=2; x.beginPath(); polyline(x,ap); x.stroke();
  }
  if(o.drawPois) o.drawPois(x, o.pois||[], XY, [ax,ay,ax+aw,ay+ah]);
  if(o.drawMission) o.drawMission(x, XY, [ax,ay,ax+aw,ay+ah]);
  if(o.drawQrf) o.drawQrf(x, function(lat,lon){ var p=P(lat,lon); return [p[0],p[1],p[2]]; }, [ax,ay,ax+aw,ay+ah]);   // NB-77 QRF pins
  if(o.dest&&o.drawTarget){ var dpp=P(o.dlat,o.dlon); if(dpp[2]>0.02) o.drawTarget(x, XY, o.dlat, o.dlon, o.destName); }
  if(o.ship){
    var sp=P(o.slat,o.slon);
    var inArea=sp[0]>=ax+6&&sp[0]<=ax+aw-6&&sp[1]>=ay+6&&sp[1]<=ay+ah-6;
    if(sp[2]>0.02&&inArea){
      var hd=o.hdg, ang=0;
      if(hd!==null&&hd!==undefined){ var np=P(Math.min(89.9,o.slat+0.05),o.slon); ang=Math.atan2(np[0]-sp[0], -(np[1]-sp[1]))*R2D+hd; }
      if(o.drawShip) o.drawShip(x, sp[0], sp[1], hd, ang, 0);
    } else {
      /* you are on the far side or off screen: arrow on the rim / edge pointing at you */
      var ux=sp[0]-cx, uy=sp[1]-cy, ul=Math.hypot(ux,uy)||1; ux/=ul; uy/=ul;
      var rr=Math.min(rc-12, Math.abs(ux)>1e-6?(aw/2-16)/Math.abs(ux):1e9, Math.abs(uy)>1e-6?(ah/2-30)/Math.abs(uy):1e9);
      var ex=cx+ux*rr, ey=cy+uy*rr, a=Math.atan2(uy,ux);
      x.fillStyle="#28e0ff"; x.beginPath(); x.moveTo(ex+Math.cos(a)*9,ey+Math.sin(a)*9);
      x.lineTo(ex+Math.cos(a+2.4)*8,ey+Math.sin(a+2.4)*8); x.lineTo(ex+Math.cos(a-2.4)*8,ey+Math.sin(a-2.4)*8); x.closePath(); x.fill();
      x.fillStyle="#bfe6ff"; x.font="bold 11px 'Segoe UI', Arial, sans-serif"; x.textAlign="center";
      x.fillText(T("nav.globe_you","YOU"), ex-ux*26, ey-uy*22);
    }
  }
  x.restore();
  /* footer: zoom + gesture hint */
  x.textBaseline="middle";
  x.textAlign="right"; x.fillStyle="#7fb4d4"; x.font="bold 11px 'Segoe UI', Arial, sans-serif";
  x.fillText("3D \u00b7 \u00d7"+(G.zoom<10?G.zoom.toFixed(1):Math.round(G.zoom)), ax+aw-4, ay+ah-8);
  x.textAlign="left"; x.fillStyle="rgba(127,180,212,0.75)"; x.font="10px 'Segoe UI', Arial, sans-serif";
  x.fillText(T("nav.globe_hint","DRAG TO SPIN \u00b7 PINCH TO ZOOM \u00b7 DOUBLE-TAP TO CENTER"), ax+4, ay+ah-8, Math.max(60,aw-90));
  x.textAlign="center";
  if(G.btn){ G.btn.style.display=(o.ship||o.dest)?"block":"none"; G.btn.textContent="\u25ce "+T("nav.globe_center","CENTER"); }
  var ms=((root.performance&&root.performance.now)?root.performance.now():now())-t0;
  if(rendered){ var st=G.stats; st.renders++; st.totalMs+=ms; st.lastMs=ms; if(ms>st.maxMs) st.maxMs=ms; }
  G.stats.lastDrawMs=ms;
}

var NavGlobe={
  init:function(h){ G.hooks=h||{}; if(h&&h.canvas) bind(h.canvas); },
  isOn:function(){ return G.on; },
  set:function(on){ G.on=!!on; G.userAt=0; G.centered=false; try{ root.localStorage.setItem(LS_KEY,G.on?"1":"0"); }catch(e){} },
  toggle:function(){ NavGlobe.set(!G.on); return G.on; },
  /* called at the start of every NAV map draw: hides globe-only controls (draw() shows them again) */
  frameStart:function(){ G.view=null; if(G.btn) G.btn.style.display="none"; },
  draw:function(x,o){ if(G.hooks.canvas) bind(G.hooks.canvas); draw(x,o); },
  syncButton:function(b){ if(!b) return; var k=G.on?"nav.planet_3d":"nav.planet_2d", d=G.on?"PLANET \u00b7 3D":"PLANET \u00b7 FLAT";
    b.setAttribute("data-i18n",k); var t=T(k,d); if(b.textContent!==t) b.textContent=t; b.title=G.on?"3D globe - tap again for the flat map":"Flat map - tap again for the 3D globe"; },
  eatClick:function(){ return now()<G.eatUntil; },
  recenter:recenter,
  /* test / tuning hooks */
  _setView:function(lat,lon,zoom){ centerOn(lat,lon); if(zoom) G.zoom=clamp(zoom,1,24); G.userAt=now(); G.frameKey=""; },
  _state:function(){ return {on:G.on,lat0:G.lat0,lon0:G.lon0,zoom:G.zoom,tex:G.tex?[G.tex.w,G.tex.h]:null,stats:G.stats,lowEnd:lowEnd()}; },
  _invalidate:function(){ G.frameKey=""; G.geom=null; },
  _drag:function(b){ G.dragging=!!b; },
  _redraw:function(){ redraw(); },
  _math:{project:project, unproject:unproject, buildGeom:buildGeom, renderTex:renderTex, slerpPts:slerpPts, wrapLon:wrapLon}
};
root.NavGlobe=NavGlobe;
if(typeof module!=="undefined"&&module.exports) module.exports=NavGlobe;
})(typeof window!=="undefined"?window:globalThis);
