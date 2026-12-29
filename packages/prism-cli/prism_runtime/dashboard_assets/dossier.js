'use strict';
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (cls) element.className = cls;
  return element;
};
function appendInlineMd(parent, text) {
  const re = /(\[[^\]]+\]\(#(?:sec-[0-7]|records|measurements|conditions)\)|\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0, m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) parent.append(document.createTextNode(text.slice(last, m.index)));
    const tok = m[0];
    if(tok.startsWith('[')){
      const [name,anchor]=tok.slice(1,-1).split('](#');
      const link=make('a',name);
      link.href='#'+select.value+'/'+(anchor.startsWith('sec-')?(anchor==='sec-0'?'overview':'document/'+(Number(anchor.slice(4))-1)):'audit/'+anchor);
      parent.append(link);
    }
    else if (tok.startsWith('**')) parent.append(make('strong', tok.slice(2, -2)));
    else parent.append(make('code', tok.slice(1, -1)));
    last = re.lastIndex;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}
function renderMarkdown(container, src) {
  container.replaceChildren();
  const lines = String(src || '').replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  const splitRow = l => l.trim().replace(/^\|/, '').replace(/([^\\])\|$/, '$1').split(/(?<!\\)\|/).map(c => c.replace(/\\\|/g, '|').trim());
  while (i < lines.length) {
    const line = lines[i];
    const mark=/^<!-- review:(conditions|measurements|records) -->$/.exec(line);
    if(mark){const dest=make('div');dest.dataset.source=mark[1];container.append(dest);i++;continue;}
    if (line==='<!-- ORIGINAL_ROWS_START -->'){
      const end=lines.indexOf('<!-- ORIGINAL_ROWS_END -->',i+1);
      if(end>i){
        const fold=make('details'),body=make('div',null,'wide');
        fold.append(make('summary','監査意見と未確定前提を原文で確認'),body);
        renderMarkdown(body,lines.slice(i+1,end).join('\n'));
        container.append(fold);i=end+1;continue;
      }
    }
    if (line.startsWith('<!-- AI_COMMENTARY_START:')) {
      const end=lines.indexOf('<!-- AI_COMMENTARY_END -->',i+1);
      if(end>i){
        const fold=make('details'),body=make('div');
        fold.append(make('summary','AIの見解を読む'),body);
        renderMarkdown(body,lines.slice(i+1,end).join('\n'));
        container.append(fold);i=end+1;continue;
      }
    }
    const figure=/^!\[([^\]]*)\]\(\.\/visuals\/([a-zA-Z0-9_-]+\.svg)\)$/.exec(line);
    if (figure) {
      const svg=current.visuals?.[figure[2]];
      if(typeof svg==='string'){
        const image=make('img'),frame=make('figure'),box=make('div',null,'wide');
        image.alt=figure[1];image.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);
        const zoom=toggle('拡大',()=>{zoom.textContent=image.classList.toggle('zoom')?'縮小':'拡大'});
        box.append(image);frame.append(box,make('figcaption',figure[1]),zoom);
        container.append(frame);
      } else container.append(make('p',figure[1]+' ・ この資料には図が収録されていません'));
      i++;continue;
    }
    if(line.startsWith('    {') || line.startsWith('    [') || line.startsWith('    # ')){
      const buf=[];
      while(i<lines.length && lines[i].startsWith('    '))buf.push(lines[i++].slice(4));
      container.append(make('pre',buf.join('\n')));continue;
    }
    if (!line.trim() || line.trim().startsWith('<!--')) { i++; continue; }
    if (line.trim().startsWith('```')) {
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) { buf.push(lines[i++]); }
      i++;
      const pre = make('pre');
      pre.append(make('code', buf.join('\n')));
      container.append(pre);
      continue;
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    if (h) {
      const el = make('h' + h[1].length);
      appendInlineMd(el, h[2]);
      container.append(el);
      i++;
      continue;
    }
    if (/^---+$/.test(line.trim())) {
      container.append(make('hr'));
      i++;
      continue;
    }
    if (line.trim().startsWith('>')) {
      const bq = make('blockquote');
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        const p = make('p');
        appendInlineMd(p, lines[i].trim().replace(/^>\s?/, ''));
        bq.append(p);
        i++;
      }
      container.append(bq);
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const table = make('table');
      const thead = make('thead'), trh = make('tr');
      for (const cell of splitRow(line)) {
        const th = make('th');
        appendInlineMd(th, cell);
        trh.append(th);
      }
      thead.append(trh);
      table.append(thead);
      i += 2;
      const tbody = make('tbody');
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        const tr = make('tr');
        for (const cell of splitRow(lines[i])) {
          const td = make('td');
          appendInlineMd(td, cell);
          tr.append(td);
        }
        tbody.append(tr);
        i++;
      }
      table.append(tbody);
      container.append(table);
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = make('ul');
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const txt = lines[i].replace(/^\s*[-*]\s+/, '');
        const task = /^\[(x|X| )\]\s+(.*)$/.exec(txt);
        const li = make('li', null, task ? 'task' : '');
        if (task) {
          const done = task[1].toLowerCase() === 'x';
          li.append(make('span', done ? '完了 ' : '未完了 ', 'chk' + (done ? '' : ' off')));
          appendInlineMd(li, task[2]);
        } else {
          appendInlineMd(li, txt);
        }
        ul.append(li);
        i++;
      }
      container.append(ul);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const ol = make('ol');
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = make('li');
        appendInlineMd(li, lines[i].replace(/^\s*\d+\.\s+/, ''));
        ol.append(li);
        i++;
      }
      container.append(ol);
      continue;
    }
    const p = make('p');
    appendInlineMd(p, line.trim());
    container.append(p);
    i++;
  }
}
const tabs = [...document.querySelectorAll('[data-panel]')];
const select = $('kind'), output = $('body');
let current, state, panel, rev = 0;
const selected = new Set();
let compare = false;
const session = sessionStorage.getItem('prism');
const title = {hg1:'HG1 着工審査', reviewer_audit:'独立監査票', hg2:'HG2 テープアウト審査', hg2_detail:'HG2 検証詳細'};
const labels = {resolved:'解消済み', pending:'判断待ち', unresolved:'未解決', disappeared:'説明なしに消失',
  interrupted:'審議中断', missing:'参照先なし', present:'参照確認済み', partial:'一部確認済み',
  unspecified:'根拠参照の記載なし', unavailable:'照合不能', malformed:'書式不明', needs_human:'人間の判断待ち',
  dissent:'反対意見あり', passed:'合格', complete:'完了', not_requested:'未要求',
  challenger:'Challenger', critic:'Critic', oracle:'Oracle Auditor'};
const label = val => Object.hasOwn(labels, val) ? labels[val] : val ?? '未確認';
async function read(path) {
  const response = await fetch('/api/' + path, {headers:{'X-Prism-Session':session || ''},cache:'no-store'});
  if (!response.ok) throw Error(String(response.status));
  return response.json();
}
function line(parent, name, value, cls='') {
  if (value == null || value === '') return;
  const el = make('div', null, 'field ' + cls);
  el.append(make('strong', name),make('div',typeof value==='object'?JSON.stringify(value,null,2):value));
  parent.append(el);
}
function toggle(text, action) {
  const btn = make('button',text);
  btn.onclick = action;
  return btn;
}
function gotoPanel(name) {
  location.hash = select.value + '/' + name;
}
function overview() {
  const m=current.summary || {};
  const r=current.review;
  if(r && !current.reader){
    const stop=r.allowed===false;
    const status=make('section',null,'card verdict '+(stop?'hold':'reviewable'));
    status.append(make('h2',stop?(current.kind==='hg1'?'承認保留':'テープアウトできません'):'審査可能 ・ 人間の判断待ち'),
                  make('p',r.reason));
    if(current.kind==='hg2')line(status,'必須検査と例外','停止 '+r.blockers+' 件 ・ 未完了 '+r.pending+' 件 ・ Waiver '+r.waivers.length+' 件');
    output.append(status);
  }
  if(!current.reader && current.kind==='hg1' && !current.partial) {
    const grid = make('div',null,'metrics');
    for (const [k,v,tab] of [['機械検査',label(m.mechanical)],['独立監査',label(m.independent)],
      ['重大異議',m.issues,'issues'],['未確定前提',m.owners,'owners'],['まとめて受け入れる項目',m.accept_count,'sign']]) {
      const box=tab?toggle('',()=>gotoPanel(tab)):make('div');
      box.append(make('span',k),make('b',typeof v==='number'?v+'件':v??'—'));
      grid.append(box);
    }
    output.append(grid);
    const card=make('section',null,'card');
    card.append(make('h2','着工判断の前に'));
    line(card,'採用計画',m.selected ? '第'+m.selected+'巡' : '未確認');
    if(m.recommendation==='dissent')line(card,'独立監査','反対意見あり');
    line(card,'Oracle監査',label(r?.oracle??state.pre_hg1_summary?.review_status?.oracle));
    card.append(make('p','一括受容には、未解決の異議と設計責任者の判断が必要な前提が含まれます。予算変更や必須検証の免除は含みません。'));
    output.append(card);
  }
  const card=make('section',null,'card');
  if(r){
    const summary=make('div',null,'summary-content');
    const text=current.markdown.split(/^## 0\. .*$/m)[1]?.split(/^## 1\. .*$/m)[0];
    if(text){
      renderMarkdown(summary,text);
      summary.classList.add('decision');
      if(!r.allowed)summary.classList.add('blocked');
      for(const table of summary.querySelectorAll('table')){
        const labels=Array.from(table.querySelectorAll('th'),th=>th.textContent);
        for(const td of table.querySelectorAll('td')){
          td.dataset.label=labels[td.cellIndex]||'';
          const inner=make('span');inner.append(...td.childNodes);td.append(inner);
        }
        const wrap=make('div',null,'wide');table.replaceWith(wrap);wrap.append(table);
      }
      output.append(summary);
    }
  }
  card.append(make('h2','資料の構成'));
  const headings=engineeringText().split('\n').filter(l=>/^#{1,2} /.test(l));
  headings.forEach((h,i)=>card.append(toggle(h.replace(/^#+ /,''),()=>{gotoPanel('document/'+i)})));
  if(!headings.length)card.append(toggle('本文を読む',()=>gotoPanel('document')));
  output.append(card);
}
function reviewStatus(){
  if(!current.reader)return;
  const brief=make('details',null,'card'),body=make('div',null,'summary-content');
  brief.append(make('summary','資料作成時　'+current.reader.status+'　·　今回の判断と前回からの変更'),body);
  renderMarkdown(body,technicalText().split(/^## 1\. .*$/m)[0]);
  output.append(brief);
}
function issueList() {
  const issues = panel==='issues', rows = current[panel] || [];
  const term=$('search').value.trim().toLowerCase();
  const chosen = issues && compare ? rows.filter(row=>selected.has(row.issue_id)) : rows.filter(row=>(!issues||((!$('role').value||row.role===$('role').value)&&
    (!$('open').checked||row.state!=='resolved')))&&Object.values(row).some(v=>JSON.stringify(v).toLowerCase().includes(term)));
  $('count').textContent=chosen.length+' / '+rows.length+' 件';
  output.replaceChildren();
  reviewStatus();
  if(!chosen.length) output.append(make('p','該当する項目はありません。'));
  const tools=make('div',null,'actions');
  for(const [name,open] of [['すべて展開',true],['すべて閉じる',false]]) tools.append(toggle(name,()=>{
    for(const el of output.querySelectorAll('details')) el.open=open;
  }));
  if(issues) {
    const compareBtn=toggle(compare?'一覧に戻る':'選択した異議を比較',()=>{compare=!compare;issueList()});
    compareBtn.disabled=!compare && selected.size<2;
    compareBtn.id='compare';
    tools.prepend(compareBtn);
  }
  output.append(tools);
  for(const row of chosen) {
    const item=make('details',null,'card finding');
    const head=make('summary');
    const identity=issues ? [label(row.role),'第'+row.iteration+'巡',row.source_id || row.issue_id].join('  ·  ') : row.id;
    head.append(make('span',identity,'identifier'),make('span',label(row.state||row.selected_state),'pill'),
      make('b',row.scope), make('span',row.summary,'excerpt'));
    const task=current.reader?.assignments.find(a=>a.ref===(issues?row.issue_id:row.id)&&a.role===(issues?row.role:'前提'));
    if(task?.active)head.append(make('small','担当案　'+({research:'要調査',verify:'要検証',decide:'要判断',unknown:'未分類'}[task.kind]||'未分類')));
    item.append(head);
    if (issues && !compare) {
      const pick=make('input'),caption=make('label');
      pick.type='checkbox';pick.checked=selected.has(row.issue_id);
      pick.onchange=()=>{
        if(pick.checked)selected.add(row.issue_id);else selected.delete(row.issue_id);
        $('compare').disabled=selected.size<2;
      };
      caption.append(pick,' 比較に追加');item.append(caption);
    }
    if(issues && compare)item.open=true;
    line(item,'記録ID',row.issue_id);
    line(item,'根拠参照',row.evidence_ref);
    if(issues)line(item,'根拠の確認状況',row.evidence_ref?label(row.reference_status):'根拠参照の記載なし');
    for(const check of row.reference_checks||[])line(item,label(check.status),check.path);
    const answer=row.planner_response;
    if (answer) {
      line(item,'設計担当の回答 · '+label(answer.response),answer.explanation,'reply');
      line(item,'回答の根拠',answer.evidence_ref);
    }
    line(item,'追加で試す不良例',row.required_bad_fixture);
    if(row.occurrences)line(item,'発生巡',row.occurrences.map(v=>'第'+v.iteration+'巡'+(v.interrupted?'（中断）':'')).join('、'));
    const raw=make('details');
    raw.append(make('summary','原票を開く'),make('pre',JSON.stringify(row,null,2)));
    item.append(raw);
    output.append(item);
  }
}
function technicalText(){
  return current.reader ? current.markdown.split('\n## Appendix. Evidence Manifest')[0] : current.markdown;
}
function engineeringText(){
  const text=technicalText();
  const start=text.search(/^## 1\. /m);
  return current.reader && start>=0 ? text.slice(start) : text;
}
function article(section) {
  const layout=make('div',null,'layout'),toc=make('details',null,'toc'),body=make('article');
  toc.open=matchMedia('(min-width: 850px)').matches;
  toc.append(make('summary','目次'));
  const source=panel==='audit' ? current.markdown.slice(technicalText().length) : engineeringText();
  renderMarkdown(body,source);
  for(const table of body.querySelectorAll('table')){
    const wrap=make('div',null,'wide'); table.replaceWith(wrap);wrap.append(table);
  }
  for(const block of body.querySelectorAll('p,pre')){
    const source=block.matches('pre') && block.textContent.startsWith('# ');
    if(!source && (!/^[{[]/.test(block.textContent.trim())||block.textContent.length<160))continue;
    const fold=make('details');let raw=block.textContent;
    if(!source)try { raw=JSON.stringify(JSON.parse(raw),null,2); }catch{}
    fold.append(make('summary',source?'編集前の原文を読む':'構造化データを表示'),make('pre',raw));block.replaceWith(fold);
  }
  const headings=[...body.querySelectorAll('h1,h2')];
  headings.forEach(h=>toc.append(toggle(h.textContent,()=>h.scrollIntoView())));
  layout.append(toc,body);output.append(layout);
  const marker=section && Array.from(body.querySelectorAll('[data-source]')).find(d=>d.dataset.source===section);
  if(marker){
    const detail=marker.nextElementSibling?.nextElementSibling;
    if(detail?.matches('details'))detail.open=true;
    marker.scrollIntoView();
  }else if(section && /^\d+$/.test(section) && headings[section])headings[section].scrollIntoView();
}
function signing(){
  const m=current.summary || {},card=make('section',null,'card');
  const gate=current.kind==='hg1'?'HG1':'HG2';
  const s=state.signing;
  card.append(make('h2','署名の手順'),make('p','この画面は閲覧専用です。審査資料と対象を照合し、所定の端末で判断してください。'));
  line(card,'審査の種類',gate);line(card,'対象コミット',current.commit);
  line(card,'署名方式',s?.mode||state.approval_mode||'未取得');
  line(card,'まとめて受け入れる項目',m.accept_count!=null?m.accept_count+'件':null);
  line(card,'受け入れる項目の照合値',m.acceptance);
  line(card,'資料 SHA-256',m.sha256);
  if(current.review){
    line(card,'Manifest SHA-256',current.review.manifest_sha256);
    if(gate==='HG2')line(card,'個別に承認する例外のID',current.review.waivers.join('、')||'なし');
    if(!current.review.allowed)line(card,'承認保留',current.review.reason);
  }
  if(!s||s.gate!==gate||current.partial||!['hg1','hg2'].includes(current.kind)){
    card.append(make('p','この資料に対応する署名情報が進捗記録にありません。完全な審査の種類の原本と外部台帳を確認してください。','notice'));
  }else{
    line(card,'署名対象 SHA-256',s.subject_sha256);
    line(card,'鍵の登録',s.owner_status);line(card,'所有者',s.owner_fingerprint);
    line(card,'リポジトリ',s.repo);line(card,'案内',s.note);
    for(const [key,name] of [['approve_cmd','承認'],['reject_cmd','差戻し']]){
      if(key==='approve_cmd'&&current.review?.allowed!==true)continue;
      const cmd=s[key];card.append(make('h3',name));
      if(!cmd || s.incomplete){card.append(make('p','完全なコマンドが取得できません。'));continue;}
      card.append(make('pre',cmd),toggle(name+'コマンドをコピー',async e=>{
        const btn=e.currentTarget;
        try{
          const [latest,checked]=await Promise.all([read('state'),read('dossier/'+current.kind)]);
          if(checked.summary?.digest!==m.digest)throw Error();
          if(latest.dossier_index?.[current.kind]?.digest!==m.digest||latest.signing?.[key]!==cmd||
             latest.signing?.gate!==gate||latest.signing.incomplete)throw Error();
          await navigator.clipboard.writeText(cmd);btn.textContent='コピーしました';
        }catch{btn.textContent='コピーできません。対象を再確認してください。'}
      }));
    }
  }
  output.append(card);
}
function viewStateFor(kind){
  const phase=state.states?.[kind];
  const names=new Map([['frozen','仕様を凍結済み'],['rejected','差し戻し済み'],
    ['approved_pending_merge','承認済み・マージ待ち'],['blocked','保留中'],['vetoed','承認不可'],
    ['EXPLORATION_BLOCKED','探索停止中'],['BLOCKED_LAYER0','必須条件を満たしていません'],
    ['BLOCKED_PENDING_CHECKS','必須検証が未完了'],['BLOCKED_REVIEWER','監査で反対意見あり']]);
  return names.has(phase) ? names.get(phase)+'（本文は審査時の記録）' : '資料作成時　'+current.reader.status;
}
async function show(){
  const id=++rev;
  const [requested,tab,section]=location.hash.slice(1).split('/');
  const kind=Object.hasOwn(title,requested)?requested:'hg1';
  $('notice').textContent='';output.replaceChildren();$('filter').hidden=true;
  select.value=kind;$('title').textContent=title[kind];
  try{
    if(current?.kind!==kind){
      const [view,doc]=await Promise.all([read('state'),read('dossier/'+kind)]);
      if(id!==rev)return;
      if(view.commit!==doc.commit||view.project!==doc.project||(!doc.partial&&view.dossier_index?.[kind]?.digest!==doc.summary.digest)) throw Error();
      current=doc;state=view;selected.clear();compare=false;
      $('role').length=1;
      for(const role of new Set((doc.issues||[]).map(x=>x.role))) $('role').add(new Option(label(role),role));
      $('project').textContent=[doc.project,doc.epoch?'Epoch '+doc.epoch:'',doc.commit?.slice(0,12)].filter(Boolean).join('   /   ');
      $('phase').textContent=kind==='hg1'&&['READY_WITH_ASSUMPTIONS','READY_TO_FREEZE','ready_for_review','awaiting_human_signature'].includes(view.states?.hg1)?'人間の判断待ち':view.states?.[kind==='hg1'?'hg1':'hg2']||'閲覧専用';
    }
    if(current.reader && !current.partial){
      const stage=viewStateFor(current.kind);
      $('phase').textContent=stage;
    }
    if(current.partial)$('notice').textContent='一部表示 · 旧形式の進捗です。全文は生成時の原本で確認してください。';
    for(const btn of tabs){
      const k=btn.dataset.panel;btn.hidden=(k==='audit'&&!current.reader)||['issues','owners'].includes(k)&&!Array.isArray(current[k]);
      if(k==='issues'||k==='owners')btn.textContent=(k==='issues'?'重大異議':'前提')+' '+(current[k]?.length??0);
    }
    panel=tabs.find(b=>b.dataset.panel===tab&&!b.hidden)?.dataset.panel||'overview';
    for(const b of tabs)b.setAttribute('aria-pressed',String(b.dataset.panel===panel));
    window.scrollTo(0,0);
    if(panel!=='overview'&&!['issues','owners'].includes(panel))reviewStatus();
    if(panel==='overview')overview();
    else if(['issues','owners'].includes(panel)){
      compare=false;$('filter').hidden=false;$('only').hidden=$('role').hidden=panel==='owners';$('search').value='';issueList();
    }else if(panel==='raw')output.append(make('pre',current.markdown,'original'));
    else if(panel==='document'||panel==='audit')article(section);
    else signing();
  }catch(e){
    if(id!==rev)return;
    current=null;$('project').textContent='';$('phase').textContent='';
    $('notice').textContent=e.message==='403'?'認証が必要です。ダッシュボードから開き直してください。':'資料が未生成、更新済み、または照合できません。ダッシュボードで状態をご確認ください。';
  }
}
for(const btn of tabs)btn.onclick=()=>gotoPanel(btn.dataset.panel);
$('role').onchange=$('open').onchange=$('search').oninput=issueList;
select.onchange=()=>{location.hash=select.value+'/overview'};
window.addEventListener('hashchange',show);
// Reading an archived report is stable. Signal a replacement without replacing the DOM.
setInterval(async()=>{
  const old=current;
  if(!old?.summary?.digest)return;
  try{
    const next=await read('state');
    if(old!==current)return;
    if(next.project!==old.project||next.commit!==old.commit||next.dossier_index?.[old.kind]?.digest!==old.summary.digest){
      $('notice').textContent='資料が更新されました。表示中は旧記録です。';
      $('notice').append(toggle('再読込',()=>{current=null;show()}));
    }else if(old.reader && !old.partial){
      state=next;
      $('phase').textContent=viewStateFor(old.kind);
    }
  }catch{ /* preserve scroll, selection and open details while offline */ }
},15000);
show();
