'use strict';
const el=id=>document.getElementById(id);
const soilLabels=['B1 · TQ','B2 · Zeolite 10% TS','B3 · Hydrochar 2% TS','B4 · Zeolite + hydrochar'];
const colors=['#c25b3a','#397dba','#258f7a','#9b65a6','#b18b24'];
const fmt=(v,n=2)=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('it-IT',{minimumFractionDigits:n,maximumFractionDigits:n}):'—';
const date=v=>v?new Date(v).toLocaleString('it-IT',{timeZone:'UTC'}):'—';
let token='',state=null,selected='',history=[],traces=[],baseConfig=null,revision=null,loaded=false,dirty=false,actionBusy=false;
let chartWindow={start:null,end:null};
let plotSeries={},activityBands=[],historyTicket=0,historyAbort=null,historyLoading=false;
let messageTimer;
function message(text,bad=false){clearTimeout(messageTimer);el('message').textContent=text;el('message').classList.toggle('error',bad);el('message').hidden=false;if(!bad)messageTimer=setTimeout(()=>{el('message').hidden=true;},12000);}
function access(){document.querySelectorAll('[data-write]').forEach(x=>x.disabled=!token||actionBusy);el('loginOpen').hidden=!!token;el('logout').hidden=!token;el('access').textContent=token?'Operatore connesso':'Visualizzazione';}
async function api(path,method='GET',body,signal){
 const headers={};if(token)headers.Authorization='Bearer '+token;if(body!==undefined)headers['Content-Type']='application/json';
 const controller=new AbortController();const abort=()=>controller.abort();signal?.addEventListener('abort',abort,{once:true});
 if(signal?.aborted)controller.abort();const timer=method==='GET'?setTimeout(abort,12000):null;
 try{
  const response=await fetch(path,{method,headers,body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',signal:controller.signal});
  let data;try{data=await response.json();}catch(e){if(e.name==='AbortError')throw e;throw Error('Risposta non valida dalla scheda');}
  if(!response.ok){if(response.status===401&&path!='/api/login'){token='';access();}throw Error(data.detail||'Richiesta non riuscita');}return data;
 }finally{clearTimeout(timer);signal?.removeEventListener('abort',abort);}
}
el('loginOpen').onclick=()=>el('loginDialog').showModal();el('cancelLogin').onclick=()=>el('loginDialog').close();
el('loginForm').onsubmit=async e=>{e.preventDefault();try{const d=await api('/api/login','POST',{password:el('password').value});token=d.token;el('password').value='';el('loginError').textContent='';el('loginDialog').close();access();message('Accesso operatore attivo. Le uscite non sono state avviate.');}catch(e){el('loginError').textContent=e.message;}};
el('logout').onclick=async()=>{try{await api('/api/logout','POST');}finally{token='';access();message('Disconnesso. I cicli locali gia avviati continuano fino a STOP o agli orari configurati.');}};
function nonce(){const data=new Uint8Array(16);crypto.getRandomValues(data);return Array.from(data,x=>x.toString(16).padStart(2,'0')).join('');}
document.querySelectorAll('[data-action]').forEach(button=>button.onclick=async()=>{
 if(!token||actionBusy)return;actionBusy=true;access();
 const target=button.dataset.target,action=button.dataset.action;
 try{await api('/api/action','POST',{action,target,seconds:action==='pulse'?Number(el(target+'Pulse').value):null,request_id:nonce()});message(action==='stop'?'Arresto richiesto: attendi OFF confermato.':action==='pulse'?'Impulso richiesto.':'Controlli abilitati: acqua secondo strategia impostata, aria secondo fasce.');await updateStatus();}
 catch(e){message(e.message,true);}finally{actionBusy=false;access();}
});
for(const [id,active] of [['mixingPause',true],['mixingResume',false]])el(id).onclick=async()=>{
 if(!token||actionBusy)return;actionBusy=true;access();
 try{await api('/api/mixing','POST',{active,request_id:nonce()});
  message(active?'Pausa richiesta: attendi entrambe le uscite OFF. Campioni sospesi.':'Letture riabilitate. Attendi nuovi campioni, poi Riprendi aria/acqua se necessario.');
  await updateStatus();await events();await updateHistory();
 }catch(e){message(e.message,true);}finally{actionBusy=false;access();}
};
function slotRow(channel,slot={on:'',off:''}){
 const row=document.createElement('div');row.className='slot';
 for(const [key,title]of [['on','ON alle'],['off','OFF alle']]){
  const label=document.createElement('label');label.textContent=title;
  const input=document.createElement('input');input.type='time';input.step='1';input.required=true;input.value=slot[key];input.dataset.side=key;input.setAttribute('data-write','');input.oninput=()=>{dirty=true;};label.append(input);row.append(label);
 }
 const remove=document.createElement('button');remove.type='button';remove.textContent='Rimuovi';remove.className='secondary';remove.setAttribute('data-write','');remove.onclick=()=>{row.remove();dirty=true;};row.append(remove);el(channel+'Slots').append(row);access();
}
el('addAir').onclick=()=>{slotRow('air');dirty=true;};el('addWater').onclick=()=>{slotRow('water');dirty=true;};
const fieldMap={temperatureEnabled:'temperature_enabled',temperatureMin:'temperature_min',temperatureMax:'temperature_max',deltaEnabled:'delta_enabled',deltaMin:'delta_min',deltaMax:'delta_max',ambientMin:'ambient_min',hysteresis:'hysteresis_c',alarmDelay:'delay_s',reminder:'reminder_min',diskMin:'disk_min_mb',soilExpected:'soil_expected'};
function loadConfig(s){
 baseConfig=JSON.parse(JSON.stringify(s.config));revision=s.revision;
 for(const k of ['air','water']){el(k+'Slots').replaceChildren();for(const slot of s.config[k].slots)slotRow(k,slot);el(k+'Q').value=s.config[k].flow_l_min??'';el(k+'Pulse').value=s.config[k].pulse_s;}
 el('pressure').value=s.config.air.pressure_bar??'';
 for(const [id,key]of Object.entries(fieldMap)){if(el(id).type==='checkbox')el(id).checked=s.config.alarms[key];else el(id).value=s.config.alarms[key]??'';}
 el('reportTime').value=s.config.report_time;el('tunnelEnabled').checked=s.config.tunnel_enabled;
 loaded=true;dirty=false;el('configState').textContent='Parametri salvati · revisione '+revision;access();
}
el('configForm').addEventListener('input',()=>{dirty=true;el('configState').textContent='Modifiche locali non ancora salvate';});
el('reloadConfig').onclick=()=>{if(state)loadConfig(state);};
const optional=id=>el(id).value.trim()===''?null:Number(el(id).value);
function buildConfig(){
 const c=JSON.parse(JSON.stringify(baseConfig));
 for(const k of ['air','water']){c[k].slots=Array.from(el(k+'Slots').children,row=>({on:row.querySelector('[data-side=on]').value,off:row.querySelector('[data-side=off]').value}));c[k].flow_l_min=optional(k+'Q');c[k].pulse_s=Number(el(k+'Pulse').value);}
 c.air.pressure_bar=optional('pressure');
 c.water.strategy='schedule';
 for(const [id,key]of Object.entries(fieldMap))c.alarms[key]=el(id).type==='checkbox'?el(id).checked:optional(id);
 c.report_time=el('reportTime').value;c.tunnel_enabled=el('tunnelEnabled').checked;return c;
}
el('configForm').onsubmit=async e=>{e.preventDefault();if(!token)return;try{const d=await api('/api/config','POST',{config:buildConfig(),revision});message(d.message);loaded=false;await updateStatus();}catch(e){message(e.message,true);}};
function addText(parent,tag,text,cls){const x=document.createElement(tag);x.textContent=text;if(cls)x.className=cls;parent.append(x);return x;}
function renderStatus(s){
 el('clock').textContent=date(s.board_time)+' · UTC · fasce Europe/Rome · v'+s.version;
 const paused=!!s.mixing?.active;
 el('mixingPause').hidden=paused;el('mixingResume').hidden=!paused;el('mixingState').hidden=!paused;
 el('mixingState').textContent=paused?'Pausa rimescolamento dal '+date(s.mixing.start_utc)+' UTC · id '+s.mixing.id+' · campioni sospesi; attendi OFF prima di intervenire.':'';
 const fresh=s.saved_age_s!==null&&s.saved_age_s<8&&!s.storage_error;
 el('connection').textContent=paused?'Pausa rimescolamento':fresh?'Acquisizione attiva':'Acquisizione da verificare';el('connection').classList.toggle('bad',!fresh&&!paused);
 el('pending').hidden=!s.control.pending;el('controlFault').textContent=(s.control.fault||s.control.incident||'')+(s.control.recovery?' · Verifica ripresa automatica aria/acqua in corso':'');el('controlDiagnostic').textContent='Riprese AUTO verificate: aria '+(s.control.recovery_by_channel?.air??0)+', acqua '+(s.control.recovery_by_channel?.water??0)+(s.control.last_control_error?' · Ultimo errore registrato: '+s.control.last_control_error:'');
 dailyFiles(s.daily);renderDrive(s.drive);el('controlNote').textContent=s.control.note+' · '+s.control.moisture_note+' · Chiudere il browser non ferma i cicli.'+(s.migration_note?' · '+s.migration_note:'');
 for(const [k,bit]of [['air',1],['water',2]]){
  const known=s.control.mask!==null&&s.control.feedback_age_s!==null&&s.control.feedback_age_s<=2;
  el(k+'Mode').textContent=s.control.mode[k];el(k+'State').textContent=(known?(s.control.mask&bit?'Comando ON':'Comando OFF'):'Riscontro ignoto')+(s.control.mode[k]==='MANUALE'?' · residuo '+fmt(s.control.manual_remaining_s[k],1)+' s':'');
  const v=s.volumes[k];
  el(k+'Volume').textContent=(v.q===null?'Portata non configurata: gli ON non sono convertibili in litri. ':'')+((v.unmodelled_s>0||v.unknown_s>0)?'Stima parziale · ':'')+'Dal reset: '+fmt(v.litres,3)+' L totali · '+fmt(v.litres/4,3)+' L/biopila (ripartizione teorica uguale). ON senza portata: '+fmt(v.unmodelled_s,1)+' s; tempo ignoto: '+fmt(v.unknown_s,1)+' s.';
 }
 el('alarms').replaceChildren();const entries=Object.values(s.alarms);if(!entries.length)addText(el('alarms'),'p','Nessun allarme attivo (le anomalie vengono filtrate per il tempo di persistenza configurato).','ok');
 for(const a of entries)addText(el('alarms'),'div',a.message+' · dal '+date(a.since_utc),'alarm');
 const t=s.telegram;el('telegramState').textContent='Telegram: '+(t.paired?'chat associata':t.configured?'token verificato, associazione da completare':'da configurare')+' · '+t.queued+' notifiche in coda'+(t.error?' · '+t.error:'')+' · verifica collegamento: '+(t.online_probe===null?'in corso':t.online_probe?'raggiungibile':'non raggiungibile');
 el('storageState').textContent='Disco libero: '+fmt(s.free_mb,0)+' MB · '+(s.storage_error||s.supervisor_error||s.journal?.error||'Archivio disponibile')+' · Registro in coda: '+fmt(s.journal?.pending??0,0)+' · Ciclo acquisizione: '+fmt(s.diagnostics?.last_acquisition_s,3)+' s';
 el('tunnelState').textContent='Cloudflare: '+s.tunnel.message;el('publicUrl').hidden=!s.tunnel.url;if(s.tunnel.url){el('publicUrl').textContent=s.tunnel.url;el('publicUrl').href=s.tunnel.url;}
 el('temperatureCards').replaceChildren();
 for(let i=1;i<=4;i++){
  const sample=s.channels['t'+i]||{},card=document.createElement('section');card.className='card';addText(card,'h3','Biopila '+i+' · T'+i);addText(card,'div',fmt(sample.temperature)+' °C','value');const ambient=s.environment.temperature;const delta=sample.temperature!==null&&sample.temperature!==undefined&&ambient!==null&&ambient!==undefined?sample.temperature-ambient:null;addText(card,'p','Δ ambiente: '+fmt(delta)+' °C');addText(card,'small',sample.status||'In attesa');el('temperatureCards').append(card);
 }
 el('ambient').textContent=fmt(s.environment.temperature);el('humidity').textContent=fmt(s.environment.humidity,1)+' %';
 el('soilCards').replaceChildren();for(let i=1;i<=4;i++){const x=s.soil['soil'+i];addText(el('soilCards'),'p',soilLabels[i-1]+': '+fmt(x.raw,0)+' ADC · '+x.status+' · solo monitoraggio');}
 if(!loaded)loadConfig(s);else if(s.revision!==revision)el('configState').textContent='Parametri cambiati da un altro accesso: ricaricali prima di salvare.';
}
let needSessions=true;
async function updateStatus(){const previous=state?.session;state=await api('/api/status');if(!selected||selected===previous&&previous!==state.session){selected=state.session;needSessions=true;historyTicket++;historyAbort?.abort();historyLoading=false;}renderStatus(state);}
function links(){for(const [id,path]of [['csv','export.csv'],['xlsx','export.xlsx'],['traceCsv','trace.csv'],['eventsCsv','events.csv']])el(id).href='/api/'+path+'?session='+encodeURIComponent(selected);}
async function sessions(){const list=await api('/api/sessions');el('session').replaceChildren();for(const s of list){const o=document.createElement('option');o.value=s.id;o.textContent=date(s.started_utc)+' · '+s.count+' campioni';el('session').append(o);}if(!list.some(x=>x.id===selected))selected=state?.session||list[0]?.id||'';el('session').value=selected;links();}
async function events(){const rows=await api('/api/events');el('events').replaceChildren();for(const r of rows){const tr=document.createElement('tr');for(const x of [date(r.utc),r.kind,r.message])addText(tr,'td',x);el('events').append(tr);}}
function chart(id,series,limits=null,step=false,shade=false){
 const canvas=el(id),rect=canvas.getBoundingClientRect(),dpr=window.devicePixelRatio||1,w=Math.max(220,rect.width),h=rect.height||220;canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);
 const values=series.flatMap(s=>s.points.map(p=>p.y)).filter(v=>typeof v==='number'&&Number.isFinite(v));
 let min=limits?limits[0]:values.length?Math.min(...values):0,max=limits?limits[1]:values.length?Math.max(...values):1;if(min===max){min-=1;max+=1;}if(!limits){const pad=(max-min)*.08;min-=pad;max+=pad;}
 const left=54,right=w-15,top=12,bottom=h-30;const times=series.flatMap(s=>s.points.map(p=>p.x)).filter(Number.isFinite);
 const start=chartWindow.start??(times.length?Math.min(...times):Date.now()-60000),end=chartWindow.end??(times.length?Math.max(...times):Date.now());
 const x=t=>left+(t-start)/Math.max(1,end-start)*(right-left),y=v=>bottom-(v-min)/(max-min)*(bottom-top);
 if(shade){
  for(const band of activityBands){
   if(!['air','water','mixing'].includes(band.channel)||!Number.isFinite(band.start)||!Number.isFinite(band.end))continue;
   const a=Math.max(start,band.start),b=Math.min(end,band.end);if(b<=a)continue;
   ctx.fillStyle=band.channel==='mixing'?'rgba(110,110,110,0.12)':band.channel==='air'?'rgba(75,125,220,0.15)':'rgba(0,155,130,0.18)';
   ctx.fillRect(x(a),top,x(b)-x(a),bottom-top);
  }
 }
 ctx.font='11px system-ui';ctx.strokeStyle='#dce6df';ctx.fillStyle='#5b746b';
 for(let i=0;i<=4;i++){const v=min+(max-min)*i/4,yy=y(v);ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(right,yy);ctx.stroke();ctx.fillText(v.toFixed(step?0:1),3,yy+4);}
 for(let i=0;i<=3;i++){const t=start+(end-start)*i/3;ctx.fillText(new Date(t).toLocaleTimeString('it-IT',{timeZone:'UTC',hour:'2-digit',minute:'2-digit'}),Math.min(right-35,Math.max(left,x(t)-15)),h-8);}
 ctx.save();ctx.beginPath();ctx.rect(left,top,right-left,bottom-top);ctx.clip();
 for(const s of series){ctx.strokeStyle=s.color;ctx.lineWidth=1.8;ctx.beginPath();let previous=null;
  for(const p of s.points){if(p.y===null||p.y===undefined||!Number.isFinite(p.y)){previous=null;continue;}if(!previous||activityBands.some(b=>b.channel==='mixing'&&b.start<p.x&&b.end>previous.x)||p.x<previous.x||(p.segment!==undefined&&previous.segment!==undefined?p.segment!==previous.segment:p.x-previous.x>(s.maxGap??6500))){ctx.moveTo(x(p.x),y(p.y));}else{if(step)ctx.lineTo(x(p.x),y(previous.y));ctx.lineTo(x(p.x),y(p.y));}previous=p;}ctx.stroke();}
 ctx.restore();if(!values.length){ctx.fillStyle='#5b746b';ctx.fillText('Nessun dato disponibile nella finestra',left+8,top+22);}
}
function limits(prefix){if(el(prefix+'Auto').checked)return null;const a=Number(el(prefix+'Min').value),b=Number(el(prefix+'Max').value);return Number.isFinite(a)&&Number.isFinite(b)&&a<b?[a,b]:null;}
function draw(){
 const points=key=>plotSeries[key]||[];
 chart('temperatureChart',[...Array.from({length:4},(_,i)=>({color:colors[i],points:points('t'+(i+1)+'_temperature')})),{color:colors[4],points:points('temperature')}],limits('temp'),false,true);
 el('materialChartTitle').textContent='Miscele B1–B4 · ADC grezzi, solo monitoraggio';
 chart('materialChart',Array.from({length:4},(_,i)=>({color:colors[i],points:points('soil'+(i+1)+'_raw')})),null,false,true);
 chart('humidityChart',[{color:colors[4],points:points('humidity')}],limits('hum'));
}
function renderDrive(d){
 if(!d)return;
 el('driveState').textContent=d.state+' · '+d.pending+' file da verificare/inviare'+(d.last_success_utc?' · ultima copia verificata: '+date(d.last_success_utc)+' UTC':'')+(d.error?' · '+d.error:'');
}
for(const [id,enabled]of [['driveResume',true],['drivePause',false]])el(id).onclick=async()=>{
 try{const d=await api('/api/drive/enabled','POST',{enabled});renderDrive(d);message(enabled?'Invio abilitato: richiede autorizzazione Google già completata.':'Invio in pausa; acquisizione e archivio locale continuano.');}catch(e){message(e.message,true);}
};
function dailyFiles(s){
 el('dailyFiles').replaceChildren();for(const f of s.files){const a=document.createElement('a');a.textContent=f.day+' · '+(f.timezone||'Europe/Rome')+' · Excel ('+Math.round(f.bytes/1024)+' kB)';a.href='/api/daily/download?name='+encodeURIComponent(f.name);a.className='button secondary';a.style.margin='4px';el('dailyFiles').append(a);}
 if(!s.files.length)addText(el('dailyFiles'),'p','Nessun giorno completato ancora archiviato. Puoi scaricare la sessione corrente sopra.');
 el('dailyState').textContent=(s.exporting?'Creazione Excel in corso. ':'')+(s.error||'Archivio locale disponibile.');
}

async function updateHistory(){
 if(!selected)return;
 const minutes=Number(el('minutes').value);if(!Number.isInteger(minutes)||minutes<1||minutes>1440){message('Finestra da 1 a 1440 minuti',true);return;}
 historyAbort?.abort();const controller=new AbortController();historyAbort=controller;const ticket=++historyTicket,requestedSession=selected;historyLoading=true;
 try{
  const payload=await api('/api/plots?session='+encodeURIComponent(requestedSession)+'&minutes='+minutes,'GET',undefined,controller.signal);
  if(ticket!==historyTicket||selected!==requestedSession)return;
  const h=payload.history;history=h.rows;plotSeries=h.series;traces=payload.trace;activityBands=payload.activity||[];
  chartWindow={start:h.window_start?Date.parse(h.window_start):null,end:h.window_end?Date.parse(h.window_end):null};
  const points=Math.max(0,...Object.values(plotSeries).map(x=>x.length));
  el('historyState').textContent=(selected===state?.session?'Sessione attuale':'Sessione storica · valori live sopra riferiti alla sessione attuale')+' · '+h.count+' campioni totali · '+h.window_count+' nella finestra · massimo '+points+' punti per curva · dettaglio adattivo, estremi preservati · '+h.gap_count+' intervalli reali >6 s · grafici aggiornati ogni 10 s; acquisizione ogni 2 s';
  draw();links();
 }catch(e){if(e.name!=='AbortError'&&ticket===historyTicket)throw e;}
 finally{if(ticket===historyTicket)historyLoading=false;}
}
el('session').onchange=async()=>{selected=el('session').value;try{await updateHistory();}catch(e){message(e.message,true);}};
el('refresh').onclick=async()=>{try{await sessions();await updateHistory();await events();}catch(e){message(e.message,true);}};
const chartIds=['minutes','tempAuto','tempMin','tempMax','humAuto','humMin','humMax'];
function saveCharts(){try{localStorage.setItem('grrinport-v1-charts',JSON.stringify(Object.fromEntries(chartIds.map(id=>[id,el(id).type==='checkbox'?el(id).checked:el(id).value]))));}catch{}}
for(const id of chartIds)el(id).onchange=()=>{saveCharts();if(id==='minutes')updateHistory().catch(e=>message(e.message,true));else draw();};
try{const settings=JSON.parse(localStorage.getItem('grrinport-v1-charts')||'{}');for(const id of chartIds)if(Object.hasOwn(settings,id)){if(el(id).type==='checkbox')el(id).checked=!!settings[id];else el(id).value=settings[id];}}catch{}
for(let i=0;i<5;i++){const span=document.createElement('span'),dot=document.createElement('i');dot.className='dot';dot.style.background=colors[i];span.append(dot,document.createTextNode(i<4?'T'+(i+1):'Ambiente'));el('legend').append(span);if(i<4){const label=document.createElement('span');label.textContent=soilLabels[i];label.style.color=colors[i];el('soilLegend').append(label);}}
el('configureTelegram').onclick=async()=>{try{const value=el('botToken').value.trim();el('botToken').value='';const d=await api('/api/telegram/config','POST',{token:value});el('pairInstructions').textContent='Apri @'+d.username+' su Telegram e invia: /start '+d.code+' . Poi premi «Ho inviato il codice». Codice valido 10 minuti.';el('pairInstructions').hidden=false;}catch(e){message(e.message,true);}};
el('pairTelegram').onclick=async()=>{try{await api('/api/telegram/pair','POST');el('pairInstructions').hidden=true;message('Chat privata associata. Le notifiche in coda verranno inviate.');await updateStatus();}catch(e){message(e.message,true);}};
el('testTelegram').onclick=async()=>{try{await api('/api/telegram/test','POST');message('Messaggio di prova inviato.');}catch(e){message(e.message,true);}};
el('changePassword').onclick=async()=>{try{const value=el('newPassword').value;el('newPassword').value='';await api('/api/password','POST',{password:value});token='';access();message('Password aggiornata: accedi di nuovo.');}catch(e){message(e.message,true);}};
el('reset').onclick=async()=>{if(el('resetConfirm').value!=='ELIMINA'){message('Scrivi ELIMINA per confermare',true);return;}if(!confirm('Eliminare tutte le acquisizioni e le stime volumetriche di questa app?'))return;try{const d=await api('/api/archive/reset','POST',{confirmation:'ELIMINA'});selected=d.session;el('resetConfirm').value='';await sessions();await updateHistory();message(d.warning||'Archivio acquisizioni azzerato. Parametri e registro operativo conservati.');}catch(e){message(e.message,true);}};
window.addEventListener('resize',draw);
let polls=0;
async function poll(){
 try{await updateStatus();polls++;}
 catch(e){el('connection').textContent='Collegamento live interrotto';el('connection').classList.add('bad');el('controlFault').textContent='Dati live non aggiornati. '+e.message;}
 finally{setTimeout(poll,2000);}
}
async function pollHistory(){
 try{
  if(state){if(needSessions||polls%30<2||!el('session').children.length){await sessions();needSessions=false;}if(!historyLoading)await updateHistory();}
 }catch(e){el('historyState').textContent='Grafici non aggiornati: '+e.message+' · Nuovo tentativo automatico; controlla lo stato live sopra.';}
 finally{setTimeout(pollHistory,10000);}
}
async function pollEvents(){try{await events();}catch{}finally{setTimeout(pollEvents,30000);}}
access();poll();setTimeout(pollHistory,500);pollEvents();
