"use strict";
// Only local, verified exports. User-controlled strings are rendered as text.
const $ = id => document.getElementById(id);
const D = JSON.parse($('data').textContent);
for (const [name,v] of Object.entries(D)) {
 if(!Array.isArray(v)) continue;
 const [header,...rows]=v;
 D[name]=rows.map(row=>Object.fromEntries(header.map((h,i)=>[h,row[i]])));
}
const by = (rs,key) => [...new Set(rs.map(r=>r[key]))];
const sum = (rs,key) => rs.reduce((n,r)=>n+r[key],0);
const max = (rs,key) => Math.max(...rs.map(r=>r[key]));
const num = n => Number(n).toLocaleString("en-US",{maximumFractionDigits:2});
const money = n => (n<0?'−':'')+'$'+num(Math.abs(n));
const cash = n => Math.abs(n)>=1e6 ? (n<0?'−':'')+'$'+num(Math.abs(n)/1e6)+'m' : money(n);
const fmt = n => n==null?'—':num(n)+'%';
const pc = (x,y) => y?100*x/y:null;
const date = s => s ? new Date(s+'-01T00:00:00Z').toLocaleDateString('en-US',{month:'short',year:'numeric',timeZone:'UTC'}) : '—';
const esc = v => String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;");
const tag = (v,c='') => '<span class="'+c+'">'+esc(v)+'</span>';
const metric = (a,b,c,css='') => '<div>'+tag(a,'label')+'<strong class="big '+css+'">'+esc(b)+'</strong><small>'+esc(c)+'</small></div>';
const row = (a,b) => '<div class="row"><span>'+esc(a)+'</span><strong>'+esc(b)+'</strong></div>';
const link = m => '<button data-go="'+esc(m)+'">'+esc(m)+'</button>';
const select=(id,options,current)=>{const el=$(id);el.replaceChildren(...options.map(([k,v])=>new Option(v,k)));el.value=String(current);};
const nums = (a,b) => a.localeCompare(b,'en');
const note = v => '<p class="note">'+esc(v)+'</p>';
const cities={IAD:'Northern Virginia',GRU:'São Paulo',LHR:'London',FRA:'Frankfurt',SIN:'Singapore',NRT:'Tokyo',SYD:'Sydney'};
const city=m=>cities[m]?m+' · '+cities[m]:m;
const labels={no_buy:'Hold',new_pop:'Open POP',power:'Power',network:'Network',fit_out:'Fit-out'};
const kind=r=>{
 const o=D.options.find(x=>x.option_id===r.option_id);
 if(r.kind==='network'&&o?.add_checkpoint_gbps&&!o.add_wan_gbps)return 'Checkpoint link';
 if(r.kind==='network'&&o?.add_wan_gbps&&!o.add_checkpoint_gbps)return 'WAN link';
 if(r.kind==='fit_out'&&o?.add_cooling_kw&&!o.add_racks&&!o.add_space_m2)return 'Cooling';
 return labels[r.kind]||r.kind;
};
const names={racks:'Racks',space:'White space',power:'IT power',cooling:'Cooling',wan:'WAN',checkpoint:'Checkpoint',fabric:'Fabric slots'};
const bound=r=>r.limiting_resource.split('|').map(n=>names[n]||n).join(' + ');
const briefBound=r=>r.capacity_blocks===0&&r.facility_kw===0?'Unbuilt':bound(r);
const B=D.block[0];
let tab=0,slot=0,s,metro,region,H,sites,metros,A,F,C,M,Q,P,rs,plan,chosen,cap,loss=100;
function table(headers,body,right=[],caption='Detail'){
 const line=(r,key)=>'<tr>'+r.map((c,i)=>'<'+key+(right.includes(i)?' class="num"':'')+'>'+c+'</'+key+'>').join('')+'</tr>';
 return '<div class="scroll"><table aria-label="'+esc(caption)+'"><thead>'+line(headers,'th')+'</thead><tbody>'+body.map(r=>line(r,'td')).join('')+'</tbody></table></div>';
}
function lineChart(xs,series,unit) {
 const h=232,w=746,p=47,base=198,right=720,span=base-14;
 const high=Math.max(1,...series.flatMap(t=>xs.map(r=>r[t[0]])));
 const step=Math.max(1,Math.ceil(high/4)),top=step*4, x=i=>p+(right-p)*i/Math.max(1,xs.length-1),y=t=>base-span*t/top;
 const svg=['<svg viewBox="0 0 '+w+' '+h+'" role="img" aria-label="'+esc(unit)+'"><g font-size="12" fill="#486171">'];
 for(let i=0;i<=4;i++){const v=step*i;svg.push('<path d="M'+p+','+y(v)+'H'+right+'" stroke="#d7e2df"/><text x="38" y="'+(y(v)+4)+'" text-anchor="end">'+num(v)+'</text>');}
 xs.forEach((a,i)=>{if(i%12===0)svg.push('<text x="'+x(i)+'" y="219" text-anchor="middle">'+esc(a.month.slice(0,4))+'</text>');});
 svg.push('</g>');
 for(const [k,label,color,stairs,dash]of series){
  let path='';xs.forEach((r,i)=>{path+=i===0?'M'+x(i)+','+y(r[k]):stairs?'H'+x(i)+'V'+y(r[k]):'L'+x(i)+','+y(r[k]);});
  svg.push('<path d="'+path+'" stroke="'+color+'" stroke-linejoin="round" stroke-width="2.8" fill="none"'+(dash?' stroke-dasharray="6 5"':'')+'/>');
 }
 for(const [i,r] of xs.entries())svg.push('<rect x="'+(x(i)-5)+'" width="11" y="5" height="193" fill="transparent"><title>'+esc(date(r.month)+' · '+series.map(([k,n])=>n+' '+num(r[k])).join(' · '))+'</title></rect>');
 return '<div class="legend">'+series.map(([,n,c])=>'<span><b style="background:'+c+'"></b>'+esc(n)+'</span>').join('')+'</div><div class="chart">'+svg.join('')+'</svg></div>';
}
function options(){
 region=$('region').value;
 const list=by(D.sites.filter(r=>region==='All'||r.region===region),'metro').sort(nums);
 select('metro',[['All','All metros'],...list.map(k=>[k,city(k)])],list.includes($('metro').value)?$('metro').value:'All');
}
function init(){
 select('scenario',[['T9','T9 · Later'],['T12','T12 · Reference'],['T15','T15 · Earlier']],'T12');
 select('horizon',[[36,'3 years · 2029'],[60,'5 years · 2031']],60);
 select('region',[['All','All regions'],['NASA','NASA'],['EMEA','EMEA'],['APAC','APAC']],'All');
 $('metro').value='All';options();tab=0;loss=100;cap=null;slot=0;render();
}
function filterData(){
 s=$('scenario').value; H=+$('horizon').value;metro=$('metro').value;region=$('region').value;
 const local=r=>(metro==='All'||r.metro===metro)&&(region==='All'||r.region===region);
 const take=r=>local(r)&&r.scenario===s&&r.horizon_months===H;
 sites=D.sites.filter(local);
 metros=by(sites,'metro').sort(nums);
 A=D.decisions.filter(take);C=D.candidates.filter(take);M=D.monthly.filter(take);
 Q=by(M,'month').sort(nums);
 F=D.forecast.filter(r=>local(r)&&r.scenario===s&&Q.includes(r.month));
 P=D.roadmap.filter(r=>local(r)&&r.scenario===s&&r.start_month<=Q.at(-1));
 rs=Q.map(month=>{
  const xs=M.filter(r=>r.month===month),f=F.filter(r=>r.month===month),a={month};
  for(const key of ['forecast_blocks','capacity_blocks','blocked_blocks','baseline_capacity_blocks','idle_blocks','served_blocks','required_it_kw','required_racks','required_m2','usable_it_kw'])a[key]=sum(xs,key);
  a.por=sum(f,'por_blocks');return a;
 });
 chosen=A.filter(r=>r.kind!=='no_buy').sort((a,b)=>nums(a.order_month,b.order_month));
}
function residual(){
 const lines=D.delivery.filter(x=>x.horizon_months===H&&x.scenario===s&&metros.includes(x.metro));
 const wait=sum(lines,'hold'),early=sum(lines,'before_ready'),late=sum(lines,'from_ready');
 if(!wait&&!early&&!late)return '';
 const keys=v=>v.split(' / ').map(x=>{
   const [id,k]=x.split('=');
   return k?esc(id)+' · '+esc(k.split('|').map(i=>names[i]||i).join(' + ')):esc(id);
 }).join('<br>');
 return '<section><h2>Would an earlier order solve the gap?</h2>'+
 note('All gaps are block-months. Work blocked before commissioning may need temporary service. Work still blocked after delivery needs another option or a roadmap change. Held projects have no ready date.')+
 table(['Metro','Before ready','From ready','On hold','Of which Evals¹','Final limits by site'],lines.filter(x=>x.before_ready+x.from_ready+x.hold).map(r=>[link(r.metro),num(r.before_ready),num(r.from_ready),num(r.hold),num(r.evals),keys(r.end_limits)]),[1,2,3,4],'Residual gaps')+
 '<div class="box warn">'+esc(num(early)+' before readiness + '+num(late)+' from readiness + '+num(wait)+' on hold = '+num(early+late+wait)+' unserved. Check mandatory milestones before committing.')+'</div>'+
 note('¹ Evaluation gaps are included once in the other columns. Open Roadmaps for the affected months. End limits describe installed resources, including tied constraints.')+'</section>';
}
function overview(){
 const peak=rs.find(r=>r.forecast_blocks===max(rs,'forecast_blocks')),focus=chosen[0],first=rs.find(r=>r.blocked_blocks>0);
 let msg=focus?'First order window · '+date(focus.order_month)+' at '+focus.pop_id:'Hold capital for this scope';
 const pick=focus?kind(focus)+' · '+cash(focus.capex_usd)+' capital · '+focus.lead_months+' months to commission · ready '+date(focus.ready_month)+'.':'No listed investment beats waiting under these assumptions.';
 const left=first?' Residual gaps begin '+date(first.month)+'.':' No residual gaps under this plan.';
 const gap=sum(rs,'blocked_blocks'),base=sum(A,'baseline_blocked_block_months');
 const parts=rs.filter(r=>r.blocked_blocks>0&&r.idle_blocks>0);
 const ranked=[...A].sort((a,b)=>nums(a.order_month||'9999',b.order_month||'9999')||nums(a.metro,b.metro));
 return '<div class="banner">'+tag('Proposed  /  '+s+'  ·  '+H+' months','label')+'<h2>'+esc(msg)+'</h2><p>'+esc(pick+left)+'</p></div>'+
 '<div class="kpis">'+metric('Peak forecast IT',num(peak.required_it_kw/1000)+' MW',num(peak.required_racks)+' racks · '+num(peak.required_m2)+' m² · '+date(peak.month))+
 metric('Capital required',cash(sum(A,'capex_usd')),chosen.length+' projects · '+cash(sum(A,'opex_usd'))+' operating cost')+
 metric('Unserved block-months',num(gap),num(base)+' without new capacity',gap?'flag':'ok')+
 metric('Net modeled benefit',cash(sum(A,'savings_usd')),'Including avoided delay exposure','ok')+'</div>'+
 '<div class="grid wide"><section><h2>Demand and deliverable capacity</h2>'+note('Whole blocks by month. Each block needs '+B.racks+' racks and '+B.it_kw+' kW of IT power within one eligible POP.')+
 lineChart(rs,[['por','Plan','#8b798f',false,true],['forecast_blocks','Forecast','#193b60'],['capacity_blocks','Capacity','#007469',true],['blocked_blocks','Blocked','#bc4818',true]],'Whole blocks by month')+
 note('Capacity is the sum of local ceilings. A spare block in one metro cannot cover another metro’s gap.')+'</section><section><h2>What is at risk?</h2>'+
 row('Blocked work without investment',cash(sum(A,'no_buy_cost_usd')))+row('Remaining delay exposure',cash(sum(A,'blocked_cost_usd')))+row('Capital and operating cost',cash(sum(A,'capex_usd')+sum(A,'opex_usd')))+
 row('Total modeled cost',cash(sum(A,'total_cost_usd')))+'<hr>'+row('Incremental idle block-months',num(sum(A,'added_idle_block_months')))+
 '<div class="box '+(parts.length?'warn':'')+'">'+esc(parts.length?num(parts.length)+' months have idle capacity and blocked demand at once. Inspect the local constraints.':'Open the capital lab to stress the value assigned to blocked work.')+'</div>'+note('A delay penalty is a modeling assumption. No cash saving has been measured. Idle exposure is reported separately to avoid double counting.')+'</section></div>'+
 '<section><div class="flex space"><h2>Acquisition calendar</h2><button id="export">Download decisions</button></div>'+note('Select a metro to inspect the bottleneck. “Start by” works back from the first gap. The economic choice may tolerate a delay.')+
 table(['Metro','POP','Choice','First gap','Start by','Order','Ready','Capital','Gap before → after'],ranked.map(a=>[link(a.metro),esc(a.pop_id||'—'),esc(kind(a)),date(a.first_gap_month),date(a.latest_start_month),date(a.order_month),date(a.ready_month),cash(a.capex_usd),num(a.baseline_blocked_block_months)+' → '+num(a.blocked_block_months)]),[7,8],'Acquisition calendar')+
 note('Gap totals use block-months. One block unavailable for two months counts as two. Each metro can take at most one listed project in this planning window.')+'</section>'+
 residual()+
 '<section><h2>Monthly resource requirements</h2>'+note('Racks, white space and IT load express unconstrained need. The service ceiling also accounts for cooling, fabric and network limits.')+
 table(['Month','Plan','Forecast','Racks','Space m²','IT kW','Usable IT kW','Served','Blocked','Idle'],rs.map(r=>[date(r.month),...[r.por,r.forecast_blocks,r.required_racks,r.required_m2,r.required_it_kw,r.usable_it_kw,r.served_blocks,r.blocked_blocks,r.idle_blocks].map(num)]),[1,2,3,4,5,6,7,8,9],'Monthly resource requirements')+'</section>';
}
const itemName={racks:'Racks',space_m2:'White space · m²',facility_kw:'Facility power · kW',cooling_kw:'Cooling · kW',wan_gbps:'WAN · Gbps',checkpoint_gbps:'Checkpoint · Gbps',fabric_slots:'Fabric cells'};
function limits(){
 const filter=r=>A.some(d=>d.decision_id===r.decision_id);
 const mats=D.materials.filter(filter).sort((a,b)=>nums(a.order_month,b.order_month));
 const values=sites.map(site=>{
   const xs=M.filter(x=>x.pop_id===site.pop_id),a=xs[0],z=xs.at(-1);
   return [esc(site.pop_id),esc(site.metro),briefBound(a),num(a.capacity_blocks),num(z.capacity_blocks),briefBound(z),num(max(xs,'forecast_blocks')),num(sum(xs,'blocked_blocks'))];
 });
 const startSite=chosen[0]?.pop_id||sites[0].pop_id;
 const opt=sites.map(x=>'<option '+(x.pop_id===startSite?'selected ':'')+'value="'+esc(x.pop_id)+'">'+esc(x.pop_id)+'</option>').join('');
 return '<section><h2>Local physical limits</h2>'+note('Each ceiling counts whole, independent blocks. A job can use one eligible fabric at one point of presence (POP). Site totals cannot be combined to qualify a single larger job.')+
 table(['POP','Metro','Initial limit','Before','After','End limit','Peak queue¹','Blocked block-months²'],values,[3,4,6,7],'Site limits')+
 note('¹ Peak demand assigned to the POP. Unplaced demand is attributed to the first local queue. ² Cumulative blocked block-months. Capacity is counted before the goodput adjustment.')+'</section>'+
 '<section><div class="flex space"><h2>Which constraint binds?</h2><label>Inspect POP<select id="pop">'+opt+'</select></label></div><div id="drill"></div></section>'+
 '<section><h2>Materials to reserve</h2>'+note('Component quantities roll up to one priced project. Each line inherits the bundle’s order and commissioning months. Confirm vendor-specific lead times before procurement.')+
 (mats.length?table(['Order','Ready','POP','Package','Item','Quantity','Unit size','Total'],mats.map(r=>[date(r.order_month),date(r.ready_month),esc(r.pop_id),esc(r.option_id),esc(itemName[r.resource]),num(r.quantity),num(r.unit_size),num(r.total_increment)]),[5,6,7],'Material takeoff'):note('The model proposes no purchase in this scope.'))+'</section>';
}
function drill(){
 const id=$('pop').value, xs=M.filter(x=>x.pop_id===id), a=xs[0],z=xs.at(-1),site=sites.find(p=>p.pop_id===id),d=A.find(q=>q.metro===site.metro);
 const keys=Object.keys(names),upper=Math.max(1,...keys.map(k=>z[k+'_limit_blocks']));
 const capTable=keys.map(k=>{
  const n=z[k+'_limit_blocks'],is=n===z.capacity_blocks;
  return [tag(names[k],is?'flag':''),num(a[k+'_limit_blocks']),num(n),'<div class="meter" style="min-width:70px"><i style="width:'+100*n/upper+'%;background:'+(is?'#b84f21':'#157a73')+'"></i></div>'];
 });
 $('drill').innerHTML='<div class="grid"><div><h3>Maximum blocks by resource</h3>'+table(['Resource','Before','After','Final ceiling'],capTable,[1,2],'Physical ceilings')+note('The lowest ceiling sets the usable limit. Ties require coordinated upgrades.')+'</div><div><h3>Facility to workload</h3>'+
 row('Incoming · kW',num(a.facility_kw)+' → '+num(z.facility_kw))+row('Reserve / design overhead',fmt(z.reserve_pct)+' / '+num(z.peak_pue_milli/1000)+'×')+
 row('Usable IT · kW',num(a.usable_it_kw)+' → '+num(z.usable_it_kw))+row('IT kW per block',num(B.it_kw))+
 row('Power limit',num(z.power_limit_blocks)+' blocks')+row('All constraints',num(z.capacity_blocks)+' blocks')+
 row('Goodput-adjusted equivalent',num(z.useful_capacity_blocks)+' blocks')+
 '<div class="box">⌊'+num(z.facility_kw)+' kW × '+num((100-z.reserve_pct)/100)+' ÷ '+num(z.peak_pue_milli/1000)+' ÷ '+num(B.it_kw)+'⌋ = '+num(z.power_limit_blocks)+' blocks</div>'+
 note('This is a peak design multiplier. Validate it separately from measured annual energy efficiency. A prospective facility has zero capacity before delivery.')+'</div></div>'+
 '<h3>Local fabric</h3><p>'+esc(site.topology)+' · '+esc(site.congestion_control)+' · '+num(site.scale_up_domain)+' devices per scale-up group · '+num(site.scale_out_gbps_per_accelerator)+' Gbps per accelerator · '+num(site.oversubscription_x100/100)+'× oversubscription · '+num(z.checkpoint_gbps)+' Gbps checkpoint total.</p>'+
 '<p class="hint">'+esc(z.fabric_gates_failed?'Failed checks: '+z.fabric_gates_failed:'Simulated design checks passed. '+B.accelerators+' accelerators per block, '+B.goodput_pct+'% assumed goodput. Verify commissioning and failure domains before allocating capacity.')+'</p>'+
 '<details><summary>Every month at '+esc(id)+'</summary>'+table(['Month','Rack count','Space m²','Facility kW','IT kW','Cooling kW','WAN Gbps','Blocks','Forecast','Blocked'],xs.map(x=>[date(x.month),...[x.racks,x.space_m2,x.facility_kw,x.usable_it_kw,x.cooling_kw,x.wan_gbps,x.capacity_blocks,x.forecast_blocks,x.blocked_blocks].map(num)]),[1,2,3,4,5,6,7,8,9],'Monthly POP detail')+'</details>';
}
// Compare unserved teams to active milestones. Coincidence is a review cue, not attribution.
function gaps(rows){
 const ids=new Set(rows.map(r=>r.decision_id));
 return D.risks.filter(r=>ids.has(r.decision_id)).sort((a,b)=>nums(a.month,b.month)||nums(a.metro,b.metro));
}
function review(rows){
 const items=gaps(rows), clashes=items.filter(v=>v.review_event_ids);
 const atRisk=items.filter(v=>v.team==='Evals');
 return '<section><h2>Which milestones need review?</h2>'+note('For the proposed purchases. A blocked team can have several events in one month. Count the gap once. Verify the affected work before moving a release.')+
 '<div class="box '+(items.length?'warn':'')+'">'+esc(num(sum(atRisk,'blocked_blocks'))+' evaluation block-months unserved. '+num(clashes.length)+' team-months with a shortfall overlap an active milestone across all teams.')+'</div>'+
 (items.length?table(['Month','Metro','Team','Forecast','Served','Blocked','Concurrent event IDs'],items.map(r=>[date(r.month),esc(r.metro),esc(r.team),num(r.forecast_blocks),num(r.served_blocks),num(r.blocked_blocks),esc(r.review_event_ids||'Base service')]),[3,4,5],'Unserved team demand'):'')+'</section>';
}
function demand(){
 const t=F.filter(f=>f.month===Q[slot]);
 const rows=P.filter(r=>r.milestone!=='Existing service').sort((a,b)=>nums(a.start_month,b.start_month)||nums(a.metro,b.metro));
 const teams=D.teams.map(r=>r.team);
 const teamRows=rs.map(r=>{
   const y={month:r.month};
   for(const team of teams)y[team]=sum(F.filter(f=>f.month===r.month&&f.team===team),'forecast_blocks');
   return y;
 });
 return '<section><h2>Workload roadmaps</h2>'+note('Requested work includes unapproved ideas. The plan includes only signed-off rows in this exercise. Confidence is descriptive, never a probability.')+
 lineChart(teamRows,[['Research','Research','#3156a5'],['Product','Product','#006f66'],['Evals','Evals','#bc4818']],'Team forecast in blocks')+
 '<div class="flex space"><h3>Trace one month</h3><label>Delivery month<select id="when">'+Q.map((m,i)=>'<option value="'+i+'" '+(i===slot?'selected':'')+'>'+date(m)+'</option>').join('')+'</select></label></div>'+
 '<div class="kpis">'+metric('Requested',num(sum(t,'requested_blocks')),'All active blocks')+metric('Plan of record',num(sum(t,'por_blocks')),'Included in this plan')+metric('Forecast',num(sum(t,'forecast_blocks')),'After historical correction')+metric('Blocked',num(rs[slot].blocked_blocks),'After proposed projects')+'</div>'+
 table(['Metro','Team','Request','Plan','Correction','Forecast','Active plan IDs'],t.map(r=>[esc(r.metro),esc(r.team),num(r.requested_blocks),num(r.por_blocks),num(r.factor_numerator)+' / '+num(r.factor_denominator),num(r.forecast_blocks),esc(r.event_ids||'—')]),[2,3,4,5],'Monthly forecast lineage')+
 note('The correction uses 12 completed months of requests and earlier frozen plans, with 8 neutral units on both sides and a 0.75–1.25 cap. Round each team to whole blocks before aggregating.')+'</section>'+
 review(A)+
 '<section><h2>Milestones and launch dates</h2>'+note('Each milestone is additive for its active months. Existing service is in the totals above. Rows can extend beyond the current horizon.')+
 table(['Metro','Team','Milestone','Starts','Ends','Blocks','Confidence','In plan','ID'],rows.map(e=>[esc(e.metro),esc(e.team),esc(e.milestone),date(e.start_month),date(e.end_month),num(e.blocks),esc(e.confidence),e.included?'Yes':tag('Excluded','flag'),esc(e.event_id)]),[5],'Roadmap events')+'</section>';
}
function reality(){
 const history=D.history.filter(x=>metros.includes(x.metro)), base=D.backtest.filter(x=>metros.includes(x.metro));
 const x=by(history,'month').sort(nums).map(m=>{
  const rows=history.filter(y=>y.month===m), a={month:m};
  for(const k of ['por_blocks','requested_blocks','consumed_blocks','unserved_blocks'])a[k]=sum(rows,k);
  return a;
 });
 function score(rs,k='corrected'){
  const n=sum(rs,'requested_blocks');
  return [fmt(pc(rs.reduce((v,r)=>v+Math.abs(r[k+'_blocks']-r.requested_blocks),0),n)),fmt(pc(sum(rs,k+'_blocks')-n,n))];
 }
 const perf=[['All origins',base],...[1,3,6,12].map(l=>[l+(l===1?' month':' months')+' ahead',base.filter(y=>y.lag_months===l)]),...D.teams.map(a=>[esc(a.team),base.filter(y=>y.team===a.team)])];
 const trial=D.challenger.filter(r=>metros.includes(r.metro));
 const slices=[['All teams',trial],...D.teams.map(a=>[esc(a.team),trial.filter(y=>y.team===a.team)])];
 const actual=sum(x,'requested_blocks'),used=sum(x,'consumed_blocks');
 return '<section><h2>How much demand went unseen?</h2>'+note('Synthetic history · 2023–26. Region and metro filters apply. Future plan and horizon do not rewrite historical evidence.')+
 '<div class="kpis">'+metric('Requested',num(actual),'Block-months')+metric('Consumed',num(used),'Delivered service')+metric('Unserved',num(actual-used),'Constrained requests','flag')+metric('Demand missed',fmt(pc(actual-used,actual)),'If using consumption alone')+'</div>'+
 lineChart(x,[['por_blocks','Frozen one-month plan','#3156a5',false,true],['requested_blocks','Requested','#006f66'],['consumed_blocks','Consumed','#bc4818']],'Historical monthly demand in blocks')+'</section>'+
 '<section><h2>Backtest at the decision date</h2>'+note('WAPE is total absolute error divided by total requests. Positive bias means overforecasting. Each observation uses only requests settled by its forecast origin. Dashes mean zero actual volume.')+
 table(['Segment','Rows','Plan WAPE','Last request WAPE','Adjusted WAPE','Adjusted bias'],perf.map(([label,rows])=>[label,num(rows.length),score(rows,'raw_por')[0],score(rows,'last_request')[0],...score(rows)]),[1,2,3,4,5],'Backtest')+
 '<div class="box warn">The backtest spans 1, 3, 6 and 12 months. Three- and five-year figures are conditional planning paths. Overlapping targets limit independence. Compare the simpler baseline by team before adopting a correction.</div></section>'+
 '<section><h2>Did switching methods help in 2026?</h2>'+note('Experimental replay. For each team and lag, choose the smallest absolute error across all metros in the preceding 12 settled target months. Keep the adjusted method on a cold start or a tie for best. Score the displayed metros only. Lower WAPE is better.')+
 table(['Team','Rows','Plan','Last request','Adjusted','Rolling choice'],slices.map(([label,rows])=>[label,num(rows.length),...['raw_por','last_request','corrected','challenger'].map(k=>score(rows,k)[0])]),[1,2,3,4,5],'2026 challenger')+
 note('This diagnostic does not change purchases. Check any improvement on a new vintage and verify that avoided delay cost also improves.')+'</section>'+
 '<section><h2>Reconcile the last closed month</h2>'+note('Variance = requested − plan. Usage variance = demand variance − unserved work. Review cancellations, timing changes and delivery losses separately.')+
 table(['Metro','Team','Frozen plan','Requests','Demand variance','Unserved','Delivered','Usage variance'],history.filter(a=>a.month===x.at(-1).month).map(r=>[esc(r.metro),esc(r.team),num(r.por_blocks),num(r.requested_blocks),num(r.requested_blocks-r.por_blocks),num(r.unserved_blocks),num(r.consumed_blocks),num(r.consumed_blocks-r.por_blocks)]),[2,3,4,5,6,7],'Last month bridge')+
 '<p class="hint">Freeze the plan by origin. At month-end reconcile deduplicated requests, blocked work and delivered service. Keep the prior snapshot. Change the next plan only after roadmap owners explain the variance and a fresh out-of-time test beats the baseline.</p></section>';
}
// One feasible dated choice per metro. Keep only cost-efficient partial plans.
function solve(budget,pct){
 const price=r=>(r.capex_usd+r.opex_usd)*100+pct*r.blocked_cost_usd;
 let front=[{spent:0,cents:0,picks:[]}];
 for(const m of metros){
  const best=new Map();
  for(const r of C.filter(r=>r.metro===m)){
   const u=best.get(r.capex_usd);
   const prefer=u&&u.kind!=='no_buy'&&(r.kind==='no_buy'||r.order_month>u.order_month||
      (r.order_month===u.order_month&&r.option_id<u.option_id));
   if(!u||price(r)<price(u)||(price(r)===price(u)&&prefer))best.set(r.capex_usd,r);
  }
  const stage=new Map();
  for (const a of front) for (const [cost,r] of best){
    const used=a.spent+cost;
    if(used>budget)continue;
    const cents=a.cents+price(r);
    if(!stage.has(used)||cents<stage.get(used).cents)stage.set(used,{spent:used,cents,picks:[...a.picks,r]});
  }
  front=[];
  for(const [,node] of [...stage].sort(([x],[y])=>x-y)){
    if(!front.length||node.cents<front.at(-1).cents)front.push(node);
  }
 }
 return front.at(-1);
}
function timing(){
 const keys=by(C.filter(c=>c.kind!=='no_buy'),'option_id').sort(nums);
 if(!keys.length)return;
 const start=chosen[0]?.option_id||keys[0];
 $('timing').hidden=false;
 select('deal',keys.map(k=>[k,k]),start);
 function compare(){
  const oid=$('deal').value, dt=$('order').value;
  const pack=D.candidates.filter(x=>x.horizon_months===H&&x.option_id===oid&&x.order_month===dt);
  const base=pack.find(x=>x.scenario===s);
  const picks=D.decisions.filter(x=>x.horizon_months===H&&x.metro===base.metro);
  const delta=x=>x.total_cost_usd-picks.find(k=>k.scenario===x.scenario).total_cost_usd;
  $('compare').innerHTML='<div class="kpis">'+metric('Ready',date(base.ready_month),base.lead_months+' months from order')+
    metric('Extra idle',num(base.added_idle_block_months),'Block-months · '+s)+
    metric('Unserved',num(base.blocked_block_months),'Block-months · '+s)+
    metric('Cost vs best choice',money(delta(base)),s+' · '+base.metro,delta(base)?'flag':'ok')+'</div>'+
   table(['Plan','Capital','Operating','Delay exposure','Total','Compared with hold¹','Above best','Blocked'],pack.map(x=>[
    esc(x.scenario),money(x.capex_usd),money(x.opex_usd),money(x.blocked_cost_usd),money(x.total_cost_usd),money(x.savings_usd),money(delta(x)),num(x.blocked_block_months)
   ]),[1,2,3,4,5,6,7],'Fixed order date across plans')+
   note('¹ A positive number favors buying. All amounts are undiscounted USD for this metro at the starting weights. Blocked and idle are measured in block-months.');
 }
 function dates(){
  const cards=C.filter(x=>x.option_id===$('deal').value).sort((a,b)=>nums(a.order_month,b.order_month));
  const best=cards.reduce((a,b)=>a.total_cost_usd<b.total_cost_usd?a:b);
  select('order',cards.map(r=>[r.order_month,date(r.order_month)]),best.order_month);
  compare();
 }
 $('order').onchange=compare;$('deal').onchange=dates;dates();
}

function finance(){
 const top=metros.reduce((t,m)=>t+max(C.filter(x=>x.metro===m),'capex_usd'),0);
 const maxCap=Math.max(1,Math.ceil(top/1000000));
 if(cap==null)cap=Math.min(maxCap,Math.ceil(sum(A,'capex_usd')/1000000));
 const tabs=D.regret.filter(x=>x.horizon_months===H&&metros.includes(x.metro));
 return '<section><h2>Which projects survive a tighter budget?</h2>'+note('Reprices every feasible order date for this plan, then chooses one project or hold per metro under a single capital ceiling. The sliders affect this panel only. Operating expense is in the objective, outside the cap.')+
 '<div class="grid"><label>Capital ceiling in millions of USD <strong id="capval"></strong><input type="range" min="0" step="0.05" max="'+maxCap+'" value="'+cap+'" id="cap"></label>'+
 '<label>Value of blocked work relative to the model <strong id="lossval"></strong><input type="range" min="0" max="200" step="5" value="'+loss+'" id="loss"></label></div><div id="solution"></div></section>'+
 '<section id="timing" hidden><h2>What if we commit on a different date?</h2>'+note('Select one package and compare the same order across plans. The date starts at this package’s lowest cost for the selected plan. Only starts that commission inside the window are available. The sliders above do not affect this comparison.')+
 '<div class="grid"><label>Project<select id="deal"></select></label><label>Order month<select id="order"></select></label></div><div id="compare"></div></section>'+
 '<section><h2>Is a decision robust to plan revisions?</h2>'+note('Compare each fixed project and order month against the best available decision under each plan. The recommendation below minimizes the largest extra cost across T9, T12 and T15, per metro, without a shared budget. No probabilities are implied.')+
 table(['Metro','Common decision','Order','T9 regret','T12 regret','T15 regret','Worst extra cost'],tabs.map(r=>[link(r.metro),esc(r.option_id==='no_buy'?'Hold':r.option_id),date(r.order_month),cash(r.T9_regret_usd),cash(r.T12_regret_usd),cash(r.T15_regret_usd),money(r.worst_regret_usd)]),[3,4,5,6],'Minimax regret')+
 note('This comparison covers all three plans regardless of the selector above. The selected horizon and geographic filters still apply.')+'</section>'+
 '<section><h2>What would change the investment decision?</h2>'+note('Sensitivity at the original prices and delay values. Break-even capital is the largest upfront amount that ties waiting for that date. A negative value means that operating cost alone exceeds the benefit.')+
 table(['Metro','Option','Order','Capital','Operating','Break-even capital','Extra idle¹','Net benefit vs hold'],A.map(r=>[link(r.metro),esc(r.kind==='no_buy'?'Hold':r.option_id),date(r.order_month),cash(r.capex_usd),cash(r.opex_usd),r.kind==='no_buy'?'—':money(r.break_even_capex_usd),num(r.added_idle_block_months),money(r.savings_usd)]),[3,4,5,6,7],'Break-even cost')+note('¹ Incremental idle block-months. Capex is charged in full, with no discounting or residual value. Extending the horizon can change which project is economical.')+'</section>';
}
// Reconstruct totals for a slider solution from its dated local ceilings.
function unserved(picks){
 const teams=[...D.teams].sort((a,b)=>b.blocked_usd_per_block_month-a.blocked_usd_per_block_month||nums(a.team,b.team));
 const amounts=Object.fromEntries(teams.map(t=>[t.team,0]));
 const needs=new Map(F.map(f=>[JSON.stringify([f.metro,f.month,f.team]),f.forecast_blocks]));
 for(const r of picks)for(const m of Q){
   let free=r.ready_month&&m>=r.ready_month?r.post_capacity_blocks:r.baseline_capacity_blocks;
   for (const t of teams){
     const n=needs.get(JSON.stringify([r.metro,m,t.team]));
     amounts[t.team]+=Math.max(0,n-free);
     free=Math.max(0,free-n);
   }
 }
 if(Object.values(amounts).reduce((x,y)=>x+y,0)!==sum(picks,'blocked_block_months'))throw Error('Service mismatch');
 return teams.map(t=>t.team+' '+num(amounts[t.team])).join(' · ');
}
function budget(){
 cap=+$('cap').value;loss=+$('loss').value;
 $('capval').textContent=cash(cap*1e6);$('lossval').textContent=loss+'%';
 const r=solve(Math.round(cap*1e6),loss), rows=r.picks;
 const g=sum(rows,'blocked_block_months'),cc=rows.filter(x=>x.kind!=='no_buy').length;
 $('solution').innerHTML='<div class="kpis">'+metric('Capital allocated',cash(r.spent),cc+' projects')+
 metric('Operating expense',cash(sum(rows,'opex_usd')),'Within horizon')+
 metric('Delay exposure',cash(sum(rows,'blocked_cost_usd')*loss/100),num(g)+' blocked block-months',g?'flag':'ok')+
 metric('Cost incl. exposure',cash(r.cents/100),'Alternative to waiting')+'</div>'+
 table(['Metro','Package','Order','Capital','Blocked','Extra idle','Objective'],rows.map(x=>[link(x.metro),esc(x.kind==='no_buy'?'Hold':x.option_id),date(x.order_month),money(x.capex_usd),num(x.blocked_block_months),num(x.added_idle_block_months),money(x.capex_usd+x.opex_usd+x.blocked_cost_usd*loss/100)]),[3,4,5,6],'Restricted portfolio')+
 '<div class="box '+(g?'warn':'')+'">'+esc('Unserved block-months with this budget · '+unserved(rows))+'</div>'+
 note('Cost weights per blocked block-month at 100% — '+D.teams.map(t=>t.team+' '+money(t.blocked_usd_per_block_month)).join(' · ')+'. The optimizer cannot waive a mandatory evaluation, compliance requirement or launch gate. Escalate uncovered work to its owner.');
}
const scenarios={demand_down_25pct:'Demand −25%',demand_up_25pct:'Demand +25%',capex_up_50pct:'Capital cost +50%',lead_plus_6m:'Lead time +6 months',milestones_later_3m:'Roadmaps +3 months',installed_feed_down_20pct:'Installed feed −20%'};
function stresses(){
 const rows=D.sensitivity.filter(r=>r.scenario===s&&r.horizon_months===H&&metros.includes(r.metro));
 const diff=r=>r.original_option_id!==r.option_id||r.original_order_month!==r.order_month;
 const summary=by(rows,'case').map(k=>{
   const z=rows.filter(r=>r.case===k);
   return [esc(scenarios[k]||k),num(z.filter(diff).length)+' / '+z.length,cash(sum(z,'capex_usd')),num(sum(z,'blocked_block_months')),num(sum(z,'added_idle_block_months')),cash(sum(z,'delta_total_cost_usd'))];
 });
 const sets=D.decisions.filter(a=>metros.includes(a.metro));
 const comp=['T9','T12','T15'].flatMap(sc=>[36,60].map(h=>{
  const zz=sets.filter(a=>a.horizon_months===h&&a.scenario===sc);
  const months=D.monthly.filter(a=>a.scenario===sc&&a.horizon_months===h&&metros.includes(a.metro));
  const pk=Math.max(...by(months,'month').map(m=>sum(months.filter(a=>a.month===m),'forecast_blocks')));
  return [tag(sc+'  /  '+h/12+' years',h===H&&sc===s?'ok':''),num(pk*B.racks),num(pk*B.space_m2),num(pk*B.it_kw/1000),cash(sum(zz,'capex_usd')),num(sum(zz,'blocked_block_months')),num(sum(zz,'added_idle_block_months')),cash(sum(zz,'total_cost_usd'))];
 }));
 return '<section><h2>What changes across the six plans?</h2>'+note('Peak resources use coincident monthly demand. Each planning window is optimized separately. Never add the three-year and five-year orders together.')+
 table(['Plan / term','Racks','White space m²','Peak IT MW','Capital','Blocked¹','Extra idle¹','Total cost'],comp,[1,2,3,4,5,6,7],'All plan versions')+
 note('¹ Block-months. Plan labels are editable planning assumptions at one cutoff, with T12 as the reference. T9 moves milestones later and reduces demand, while T15 brings them forward and increases demand.')+'</section>'+
 '<section><h2>Stress tests for '+s+' · '+H/12+' years</h2>'+note('Each row changes one assumption, then reselects the project and date. A change is a different project, order month or decision to hold. Deltas compare total cost including the blocked-work penalty with the original scenario.')+
 table(['Changed assumption','Decisions changed','Capital','Blocked¹','Extra idle¹','Cost change'],summary,[1,2,3,4,5],'Stress comparison')+
 '<p class="hint">If lead time exceeds the time left, a purchase cannot erase the first shortfall. Test an alternative supplier, an existing qualified site or a roadmap change before committing to a launch.</p></section>'+
 '<section><h2>Project response</h2>'+table(['Metro','Adjustment','Original','Original order','Revised','Revised order','Ready','Δ blocked¹','Δ idle¹'],rows.map(r=>[link(r.metro),esc(scenarios[r.case]||r.case),esc(r.original_option_id),date(r.original_order_month),tag(r.option_id,diff(r)?'flag':''),date(r.order_month),date(r.ready_month),num(r.delta_blocked_block_months),num(r.delta_added_idle_block_months)]),[7,8],'Changed projects')+'</section>';
}
function exportCSV(){
 const keys=Object.keys(A[0]), q=v=>'"'+(typeof v==='string'&&/^[=+@-]/.test(v)?"'":'')+String(v).replaceAll('"','""')+'"';
 const txt=[keys,...A.map(a=>keys.map(k=>a[k]))].map(r=>r.map(q).join(',')).join('\r\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([txt],{type:'text/csv'}));a.download='proposed-'+s+'-'+H+'m.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500);
}
function render(){
 filterData();
 const tabs=['Acquisitions','Site limits','Roadmaps','Capital lab','Sensitivity','Plan vs actual'];
 $('tabs').innerHTML=tabs.map((t,i)=>'<button data-tab="'+i+'" aria-pressed="'+(i===tab)+'">'+t+'</button>').join('');
 $('view').innerHTML=[overview,limits,demand,finance,stresses,reality][tab]();
 if(tab===0)$('export').onclick=exportCSV;
 if(tab===1){$('pop').onchange=drill;drill();}
 if(tab===2)$('when').onchange=e=>{slot=+e.target.value;render();$('when').focus({preventScroll:true});};
 if(tab===3){$('cap').oninput=budget;$('loss').oninput=budget;budget();timing();}
 $('source').textContent='Input cutoff '+D.as_of+' · NASA denotes North and South America in this example. Reproducibility key '+D.key+'.';
}
$('print').onclick=()=>window.print();$('reset').onclick=init;
for(const key of ['scenario','horizon','region','metro'])$(key).onchange=()=>{if(key==='region')options();slot=0;cap=null;loss=100;render();};
$('tabs').onclick=e=>{if(e.target.dataset.tab){tab=+e.target.dataset.tab;render();document.querySelector('[data-tab="'+tab+'"]').focus({preventScroll:true});}};
$('view').onclick=e=>{if(e.target.dataset.go){$('metro').value=e.target.dataset.go;tab=1;cap=null;loss=100;render();$('tabs').scrollIntoView();}};
init();
