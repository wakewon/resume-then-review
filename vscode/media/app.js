'use strict';
const host = acquireVsCodeApi();
const $ = id => document.getElementById(id);
const all = q => Array.from(document.querySelectorAll(q));
const post = (type, data={}) => host.postMessage({type,...data});
const text = (id,value) => { $(id).textContent = value; };
const element = (tag,value,cls) => {
  const el=document.createElement(tag);
  if (value!==undefined) el.textContent=value;
  if (cls) el.className=cls;
  return el;
};
let rows=[], selected, running=[], activeTab='sessions', busy=false, connected=false, keyScope, demo=false;
const tabs=['sessions','setup','gateway'];
const labels={
  enrolled:'待开始',active:'活动中',complete_candidate:'候选完成',idle_unfinished:'尚未完成',
  error:'执行报错',quota:'等待额度',native_resume_pending:'等待原生恢复',closed_without_completion:'已关闭',
  interrupted:'中断',unconfirmed_exit:'结果未确认',reviewed:'已终审',hold:'等待处理',uncertain:'结果未知',
  handoff_ready:'审阅包已就绪',queued_unverified:'队列待核实',claimed:'已认领',dispatching:'执行中',
  recovered:'已恢复',invalidated:'已失效',disabled:'已停用',open:'运行中',closed:'已退出',ended:'已结束',unknown:'未知',
  'ready (dry-run)':'条件已满足','quiet period incomplete':'等待静默期结束',
  'no validated final completion':'尚未收到有效完成标记','waiting for session close':'等待会话关闭',
  'external jobs unknown or active':'外部作业尚未确认或正在运行','no unresolved quota stop':'没有待恢复的限额事件',
  'selected goal already reached a validated final stop':'目标已完成，无需恢复',
  'waiting for managed owner to exit':'等待托管进程退出',
  'observe-only session; never reopens VS Code':'观察模式不自动恢复',
  'already claimed; not retried':'已认领，不重复提交','deadline reached':'已到期',
  'waiting for successful Claude result and exit':'等待 Claude 成功返回并退出',
  'native/manual start or progress already seen':'已检测到手动或原生进展',
  'reset/grace period not reached':'等待重置时间及宽限期',
  'native waiting disabled; confirm a new reset time':'原生等待已关闭，需重新确认重置时间',
  'no trusted reset time or native reset signal':'尚无可信重置时间',
  'Codex review failed':'Codex 终审失败，请核对登录和可用性',
  'completion classifier did not confirm full finish':'网关未确认全部完成'
};
const label = value => labels[value] || value || '已满足';
const stamp = value => new Date(value).toLocaleString('zh-CN',{hour12:false});
function notice(message,error=false) {
  $('notice').hidden=!message;
  $('notice').classList.toggle('error',error);
  $('notice').firstElementChild.textContent=message;
  if (message) window.scrollTo(0,0);
}
function tab(name,id) {
  if (!tabs.includes(name)) return;
  activeTab=name;
  for (const n of tabs) $(n).hidden=n!==name;
  all('[data-tab]').forEach(b=>{
    b.classList.toggle('selected',b.dataset.tab===name);
    b.setAttribute('aria-current',b.dataset.tab===name?'page':'false');
  });
  if (id) select(id);
  notice(''); window.scrollTo(0,0);
}
function select(id) {
  if (selected!==id) { $('dryResult').hidden=true; $('timeline').hidden=true; text('events','查看事件'); }
  selected=id;
  render();
}
function render() {
  const empty=!rows.length;
  $('empty').hidden=!empty;
  $('sessionLayout').hidden=empty;
  $('demo').hidden=demo;
  $('source').value=demo?'demo':'main';
  text('count',rows.length);
  text('scopeTitle',(demo?'示例库':'正式库')+' · '+rows.length+' 个登记 · '+running.length+' 个监控中');
  text('footnote',demo?'示例数据独立存储':'本地运行');
  $('list').replaceChildren();
  if (empty) return;
  const row=rows.find(r=>r.session===selected) || rows[rows.length-1];
  if (selected!==row.session) return select(row.session);
  for (const r of rows.slice().reverse()) {
    const item=element('button',undefined,'entry'+(r===row?' active':''));
    const latest=r.actions.at(-1);
    item.append(element('strong',r.goal+' · '+r.session.slice(0,8)),
      element('span',(r.mode==='managed'?'托管':'观察')+' · '+(running.includes(r.session)?'监控中':label(latest?.status || (!r.enabled?'disabled':r.phase)))));
    item.onclick=()=>select(r.session);
    $('list').append(item);
  }
  const last=row.actions.at(-1);
  const live=running.includes(selected);
  const finished=row.actions.some(a=>a.action==='review');
  const inactive=!row.enabled || Date.parse(row.deadline)<=Date.now();
  const phase=live?'监控中':label(last?.status || row.phase);
  text('goalTitle',row.goal); text('location',row.workspace); text('uuid',row.session);
  text('phase',phase);
  $('phase').className='tag '+(live || last?.status==='reviewed'?'ok':['hold','uncertain'].includes(last?.status)?'bad':'');
  $('start').hidden=!live&&(inactive||finished||!row.all_external_jobs_tracked);
  text('start',live?'停止监控':'启动监控');
  $('launch').hidden=inactive || row.mode!=='managed'|| row.phase!=='enrolled'|| row.claude_model!=='haiku';
  $('reset').hidden=inactive || row.mode!=='managed' || !row.incident || row.incident.manual_attempt ||
    row.incident.progress || row.incident.native_seen;
  document.querySelector('.bottom').hidden=inactive;
  $('disable').hidden=inactive; $('jobStart').hidden=inactive; $('jobDone').hidden=inactive||!row.jobs.length;
  $('verdict').hidden=!row.actions.some(a=>['reviewed','handoff_ready'].includes(a.status));
  const facts=$('facts'); facts.replaceChildren();
  const add=(k,v)=>facts.append(element('dt',k),element('dd',v));
  add('登记状态',!row.enabled?'已停用':inactive?'已过期':live?'监控中':'已登记，未监控');
  add('运行方式',(row.mode==='managed'?'托管 · '+(row.claude_model||'模型未记录'):'观察')+' · '+label(row.host));
  add('终审方式',({cli:'Codex CLI',gui:'Codex GUI',dot:'Dot 审阅包','gui-queue':'GUI 队列'})[row.review]+' · 静默 '+row.idle_seconds+' 秒'+(row.require_close?' · 需关闭':''));
  add('终审条件',finished?'已认领，不重复提交':label(row.review_gate));
  add('额度恢复',label(row.recovery_gate));
  if (row.incident?.reset_at) add('重置时间',stamp(row.incident.reset_at*1000));
  add('外部作业',row.jobs.join('、') || (row.all_external_jobs_tracked?'无已登记的运行中作业':'未确认'));
  add('有效期至',stamp(row.deadline));
  $('actionList').replaceChildren();
  for (const a of row.actions) {
    const line=element('div');
    line.append(element('strong',(a.action==='review'?'终审':'恢复')+' · '+label(a.status)),element('div',stamp(a.ts),'help'));
    if (a.body.reason) line.append(element('div',label(a.body.reason)));
    if (a.body.warning) line.append(element('div',a.body.warning));
    $('actionList').append(line);
  }
}
const fields=['base','provider','model','auth','limit'];
const config=()=>Object.fromEntries(fields.map(k=>[k,k==='limit'?Number($(k).value):$(k).value.trim()]));
function binding(g) {return [g.provider,g.base.replace(/\/+$/,''),g.auth].join('|');}
function preview() {
  const g=config();
  const raw=g.base.replace(/\/+$/,'');
  const url=raw+(raw.endsWith('/v1')?'':'/v1')+(g.provider==='anthropic'?'/messages':'/chat/completions');
  text('endpoint',raw?'POST  '+url:'请填写网关地址，接口路径将自动补全。');
  const bound=keyScope===binding(g);
  text('keyState',bound?'密钥已保存':'当前端点未绑定密钥');
  text('enterKey',bound?'更换密钥':'录入密钥');
}
window.addEventListener('message',({data:m})=>{
  if (m.type==='state') {
    rows=m.rows; demo=m.demo; running=m.running;
    text('project',m.project || '尚未选择文件夹');
    $('workspace').hidden=!m.workspace;
    render();
  } else if (m.type==='project') {
    selected=undefined; $('session').value=''; $('timeline').hidden=$('dryResult').hidden=true;
    text('pickHelp','在目标 Claude 会话里单独发送复制的消息，然后查找会话。');
  } else if (m.type==='tab') tab(m.tab,m.id);
  else if (m.type==='notice') notice(m.message,m.error);
  else if (m.type==='busy') {
    busy=m.value;
    $('progress').hidden=!busy;
    $('source').disabled=busy;
    all('button:not([data-tab]):not(#dismiss)').forEach(b=>b.disabled=busy);
  } else if (m.type==='pick') text('pickHelp','WATCH_PICK '+m.code);
  else if (m.type==='picked') $('session').value=m.id;
  else if (m.type==='gateway') {
    for (const f of fields) $(f).value=m.gateway[f];
    connected=m.enabled;
    $('enable').checked=connected;
    keyScope=m.hasKey?binding(m.gateway):null;
    $('forget').hidden=!m.stored;
    $('judgeOff').hidden=!connected;
    $('gatewayDot').classList.toggle('on',connected);
    $('judgeState').className='tag'+(connected?' ok':'');
    text('judgeState',connected?'已启用':'未启用');
    text('judgeSummary',connected?'网关 · '+m.gateway.model:'网关判断已关闭');
    preview();
  } else if (m.type==='events' && selected===m.id) {
    const list=$('timeline'); list.replaceChildren(); list.hidden=false; text('events','收起事件');
    for (const e of m.events.slice().reverse()) {
      const item=element('div');
      item.append(element('time',stamp(e.ts)),element('span',e.event+(e.detail?.reason?' · '+label(e.detail.reason):'')));
      list.append(item);
    }
  } else if (m.type==='dry' && selected===m.id) {
    $('dryResult').hidden=false;
    text('dryResult','模拟检查 · 终审 '+label(m.result.review)+'，恢复 '+label(m.result.resume)+'。未发出请求。');
  }
});
all('[data-tab],[data-go]').forEach(b=>b.onclick=()=>tab(b.dataset.tab||b.dataset.go));
all('[data-folder]').forEach(b=>b.onclick=()=>post('folder',{kind:b.dataset.folder}));
$('source').onchange=()=>post('source',{demo:$('source').value==='demo'});
$('demo').onclick=()=>post('source',{demo:true});
$('dismiss').onclick=()=>notice('');
for(const k of ['refresh','hooks','pick','find','forget','judgeOff']) $(k).onclick=()=>post(k);
for(const k of ['launch','disable','verdict','dry','reset']) $(k).onclick=()=>post(k,{id:selected});
$('events').onclick=()=>{
  if ($('timeline').hidden) post('events',{id:selected});
  else { $('timeline').hidden=true; text('events','查看事件'); }
};
$('start').onclick=()=>post(running.includes(selected)?'stop':'start',{id:selected});
for(const k of ['jobStart','jobDone']) $(k).onclick=()=>post('job',{id:selected,done:k==='jobDone'});
$('mode').onchange=()=>{
  $('observe').hidden=$('mode').value==='managed';
  $('managed').hidden=!$('observe').hidden;
};
$('enroll').onsubmit=e=>{
  e.preventDefault();
  post('enroll',{form:{mode:$('mode').value,session:$('session').value,goal:$('goal').value,
    review:$('review').value,idle:Number($('idle').value),hours:Number($('hours').value),
    external:$('external').checked,close:$('close').checked}});
};
for(const f of fields) $(f).oninput=preview;
for(const k of ['enterKey','save']) $(k).onclick=()=>post(k,{gateway:config()});
$('config').onsubmit=e=>{
  e.preventDefault();
  post('test',{gateway:config(),enable:$('enable').checked});
};
setInterval(()=>{if (!busy && activeTab==='sessions' && !document.hidden && rows.some(r=>r.enabled)) post('refresh',{quiet:true});},15000);
post('ready');
