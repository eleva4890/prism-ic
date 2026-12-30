'use strict';
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (cls) element.className = cls;
  return element;
};
function appendInlineMd(parent, text) {
  const literal = s => s.replace(/&#(124|60|62|91|93|96|42|92|38|126);/g, (_,n)=>String.fromCharCode(Number(n)));
  const re = /(\[[^\]]+\]\(#(?:sec-(?:[0-9]+|summary|architecture|contract|feasibility|requirements|budgets|search|plots|candidates|risks|dissent|decision)|records|measurements|conditions)\)|\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0, m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) parent.append(document.createTextNode(literal(text.slice(last, m.index))));
    const tok = m[0];
    if(tok.startsWith('[')){
      const [name,anchor]=tok.slice(1,-1).split('](#');
      const link=make('a',name);
      link.href='#'+select.value+'/'+(anchor.startsWith('sec-')?(['sec-0','sec-summary'].includes(anchor)?'overview':'document/'+(/^sec-\d+$/.test(anchor)?Number(anchor.slice(4))-1:anchor)):'audit/'+anchor);
      parent.append(link);
    }
    else if (tok.startsWith('**')) parent.append(make('strong', tok.slice(2, -2)));
    else parent.append(make('code', tok.slice(1, -1)));
    last = re.lastIndex;
  }
  if (last < text.length) parent.append(document.createTextNode(literal(text.slice(last))));
}
function renderMarkdown(container, src) {
  container.replaceChildren();
  const lines = String(src || '').replace(/\r\n?/g, '\n').split('\n');
  let i = 0;
  const splitRow = l => l.trim().replace(/^\|/, '').replace(/([^\\])\|$/, '$1').split(/(?<!\\)\|/).map(c => c.replace(/\\\|/g, '|').trim());
  while (i < lines.length) {
    const line = lines[i];
    const anchor=/^<a id="(sec-(?:summary|architecture|contract|feasibility|requirements|budgets|search|plots|candidates|risks|dissent|decision))"><\/a>$/.exec(line);
    if(anchor){if(container.lastElementChild?.matches('h2'))container.lastElementChild.dataset.section=anchor[1];i++;continue;}
    const mark=/^<!-- review:(conditions|measurements|records) -->$/.exec(line);
    if(mark){const dest=make('div');dest.dataset.source=mark[1];container.append(dest);i++;continue;}
    if (line==='<!-- ORIGINAL_ROWS_START -->'){
      const end=lines.indexOf('<!-- ORIGINAL_ROWS_END -->',i+1);
      if(end>i){
        const fold=make('details'),body=make('div',null,'wide');
        fold.append(make('summary',ui('ui.original')),body);
        renderMarkdown(body,lines.slice(i+1,end).join('\n'));
        container.append(fold);i=end+1;continue;
      }
    }
    if (line.startsWith('<!-- AI_COMMENTARY_START:')) {
      const end=lines.indexOf('<!-- AI_COMMENTARY_END -->',i+1);
      if(end>i){
        const fold=make('details'),body=make('div');
        fold.append(make('summary',ui('ui.read_ai_commentary')),body);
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
        const zoom=toggle(ui('ui.expand'),()=>{zoom.textContent=image.classList.toggle('zoom')?ui('ui.shrink'):ui('ui.expand')});
        box.append(image);frame.append(box,make('figcaption',figure[1]),zoom);
        container.append(frame);
      } else container.append(make('p',figure[1]+ui('ui.figure_not_included')));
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
          li.append(make('span', done ? ui('ui.complete_label') : ui('ui.incomplete_label'), 'chk' + (done ? '' : ' off')));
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
const title = {hg1:ui('ui.hg_spec_freeze_review'), reviewer_audit:ui('ui.independent_audit'), hg2:ui('ui.hg_tapeout_review'), hg2_detail:ui('ui.hg_verification_details')};
const labels = {resolved:ui('ui.resolved'), pending:ui('ui.awaiting_decision'), unresolved:ui('ui.open'), disappeared:ui('ui.missing_without_explanation'),
  interrupted:ui('ui.review_interrupted'), missing:ui('ui.reference_not_found'), present:ui('ui.reference_found'), partial:ui('ui.partially_matched'),
  unspecified:ui('ui.no_reference_supplied'), unavailable:ui('ui.cannot_verify'), malformed:ui('ui.unknown_format'), needs_human:ui('ui.awaiting_human_decision_label'),
  dissent:ui('ui.objections_raised'), passed:ui('ui.passed'), complete:ui('ui.complete'), not_requested:ui('ui.not_requested'),
  challenger:'Challenger', critic:'Critic', oracle:'Oracle Auditor'};
const label = val => Object.hasOwn(labels, val) ? labels[val] : val ?? ui('ui.unconfirmed');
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
    status.append(make('h2',stop?(current.kind==='hg1'?ui('ui.approval_on_hold'):ui('ui.tapeout_is_blocked')):ui('ui.ready_for_human_review')),
                  make('p',r.reason));
    if(current.kind==='hg2')line(status,ui('ui.required_checks_and_waivers'),ui('ui.blocked')+r.blockers+ui('ui.pending')+r.pending+ui('ui.waivers')+r.waivers.length+ui('ui.record_suffix'));
    output.append(status);
  }
  if(!current.reader && current.kind==='hg1' && !current.partial) {
    const grid = make('div',null,'metrics');
    for (const [k,v,tab] of [[ui('ui.mechanical_checks'),label(m.mechanical)],[ui('ui.independent_review'),label(m.independent)],
      [ui('ui.major_objections'),m.issues,'issues'],[ui('ui.open_assumptions'),m.owners,'owners'],[ui('ui.items_requiring_explicit_acceptance'),m.accept_count,'sign']]) {
      const box=tab?toggle('',()=>gotoPanel(tab)):make('div');
      box.append(make('span',k),make('b',typeof v==='number'?v+ui('ui.count_suffix'):v??'—'));
      grid.append(box);
    }
    output.append(grid);
    const card=make('section',null,'card');
    card.append(make('h2',ui('ui.before_starting_development')));
    line(card,ui('ui.selected_plan'),m.selected ? ui('ui.round_label')+m.selected+ui('ui.round_suffix') : ui('ui.unconfirmed'));
    if(m.recommendation==='dissent')line(card,ui('ui.independent_review'),ui('ui.objections_raised'));
    line(card,ui('ui.verifier_audit'),label(r?.oracle??state.pre_hg1_summary?.review_status?.oracle));
    card.append(make('p',ui('ui.acceptance_covers_unresolved_objections_and_open')));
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
  card.append(make('h2',ui('ui.contents_label')));
  const headings=engineeringText().split('\n').filter(l=>/^#{1,2} /.test(l));
  headings.forEach((h,i)=>card.append(toggle(h.replace(/^#+ /,''),()=>{gotoPanel('document/'+i)})));
  if(!headings.length)card.append(toggle(ui('ui.read_dossier'),()=>gotoPanel('document')));
  output.append(card);
}
function reviewStatus(){
  if(!current.reader)return;
  const brief=make('details',null,'card'),body=make('div',null,'summary-content');
  brief.append(make('summary',ui('ui.at_issue')+current.reader.status+ui('ui.decision_and_changes')),body);
  renderMarkdown(body,technicalText().split(/^## 1\. .*$/m)[0]);
  output.append(brief);
}
function issueList() {
  const issues = panel==='issues', rows = current[panel] || [];
  const term=$('search').value.trim().toLowerCase();
  const chosen = issues && compare ? rows.filter(row=>selected.has(row.issue_id)) : rows.filter(row=>(!issues||((!$('role').value||row.role===$('role').value)&&
    (!$('open').checked||row.state!=='resolved')))&&Object.values(row).some(v=>JSON.stringify(v).toLowerCase().includes(term)));
  $('count').textContent=chosen.length+' / '+rows.length+ui('ui.record_suffix');
  output.replaceChildren();
  reviewStatus();
  if(!chosen.length) output.append(make('p',ui('ui.no_matches')));
  const tools=make('div',null,'actions');
  for(const [name,open] of [[ui('ui.expand_all'),true],[ui('ui.collapse_all'),false]]) tools.append(toggle(name,()=>{
    for(const el of output.querySelectorAll('details')) el.open=open;
  }));
  if(issues) {
    const compareBtn=toggle(compare?ui('ui.back_to_list'):ui('ui.compare_selected_objections'),()=>{compare=!compare;issueList()});
    compareBtn.disabled=!compare && selected.size<2;
    compareBtn.id='compare';
    tools.prepend(compareBtn);
  }
  output.append(tools);
  for(const row of chosen) {
    const item=make('details',null,'card finding');
    const head=make('summary');
    const identity=issues ? [label(row.role),ui('ui.round_label')+row.iteration+ui('ui.round_suffix'),row.source_id || row.issue_id].join('  ·  ') : row.id;
    head.append(make('span',identity,'identifier'),make('span',label(row.state||row.selected_state),'pill'),
      make('b',row.scope), make('span',row.summary,'excerpt'));
    const task=current.reader?.assignments.find(a=>a.ref===(issues?row.issue_id:row.id)&&a.role===(issues?row.role:'前提'));
    if(task?.active)head.append(make('small',ui('ui.suggested_role')+({research:ui('ui.research'),verify:ui('ui.verify_label'),decide:ui('ui.decide_label'),unknown:ui('ui.unassigned_label_short')}[task.kind]||ui('ui.unassigned_label_short'))));
    item.append(head);
    if (issues && !compare) {
      const pick=make('input'),caption=make('label');
      pick.type='checkbox';pick.checked=selected.has(row.issue_id);
      pick.onchange=()=>{
        if(pick.checked)selected.add(row.issue_id);else selected.delete(row.issue_id);
        $('compare').disabled=selected.size<2;
      };
      caption.append(pick,ui('ui.add_to_comparison'));item.append(caption);
    }
    if(issues && compare)item.open=true;
    line(item,ui('ui.record_id'),row.issue_id);
    line(item,ui('ui.evidence_reference'),row.evidence_ref);
    if(issues)line(item,ui('ui.reference_status'),row.evidence_ref?label(row.reference_status):ui('ui.no_reference_supplied'));
    for(const check of row.reference_checks||[])line(item,label(check.status),check.path);
    const answer=row.planner_response;
    if (answer) {
      line(item,ui('ui.design_response')+label(answer.response),answer.explanation,'reply');
      line(item,ui('ui.response_evidence'),answer.evidence_ref);
    }
    line(item,ui('ui.additional_negative_control'),row.required_bad_fixture);
    if(row.occurrences)line(item,ui('ui.rounds'),row.occurrences.map(v=>ui('ui.round_label')+v.iteration+ui('ui.round_suffix')+(v.interrupted?ui('ui.interrupted_label'):'')).join('、'));
    const raw=make('details');
    raw.append(make('summary',ui('ui.open_record')),make('pre',JSON.stringify(row,null,2)));
    item.append(raw);
    output.append(item);
  }
}
function technicalText(){
  return current.reader ? current.markdown.split(current.reader.language ? '\n<!-- review:appendix -->\n' : '\n## Appendix. Evidence Manifest')[0] : current.markdown;
}
function engineeringText(){
  const text=technicalText();
  const start=text.search(/^## 1\. /m);
  return current.reader && start>=0 ? text.slice(start) : text;
}
function article(section) {
  const layout=make('div',null,'layout'),toc=make('details',null,'toc'),body=make('article');
  toc.open=matchMedia('(min-width: 850px)').matches;
  toc.append(make('summary',ui('ui.contents_label_short')));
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
    fold.append(make('summary',source?ui('ui.read_original_text'):ui('ui.show_structured_data')),make('pre',raw));block.replaceWith(fold);
  }
  const headings=[...body.querySelectorAll('h1,h2')];
  headings.forEach(h=>toc.append(toggle(h.textContent,()=>h.scrollIntoView())));
  layout.append(toc,body);output.append(layout);
  const marker=section && Array.from(body.querySelectorAll('[data-source]')).find(d=>d.dataset.source===section);
  if(marker){
    const detail=marker.nextElementSibling?.nextElementSibling;
    if(detail?.matches('details'))detail.open=true;
    marker.scrollIntoView();
  }else if(section?.startsWith('sec-'))headings.find(h=>h.dataset.section===section)?.scrollIntoView();
  else if(section && /^\d+$/.test(section) && headings[section])headings[section].scrollIntoView();
}
function signing(){
  const m=current.summary || {},card=make('section',null,'card');
  const gate=current.kind==='hg1'?'HG1':'HG2';
  const s=state.signing;
  card.append(make('h2',ui('ui.signing_instructions_label')),make('p',ui('ui.read_only_verify_the_dossier_and')));
  line(card,ui('ui.gate'),gate);line(card,ui('ui.target_commit'),current.commit);
  line(card,ui('ui.signing_method'),s?.mode||state.approval_mode||ui('ui.unavailable'));
  line(card,ui('ui.items_requiring_explicit_acceptance'),m.accept_count!=null?m.accept_count+ui('ui.count_suffix'):null);
  line(card,ui('ui.acceptance_digest'),m.acceptance);
  line(card,ui('ui.document_sha'),m.sha256);
  if(current.review){
    line(card,'Manifest SHA-256',current.review.manifest_sha256);
    if(gate==='HG2')line(card,ui('ui.required_waiver_ids'),current.review.waivers.join('、')||ui('ui.none'));
    if(!current.review.allowed)line(card,ui('ui.approval_on_hold'),current.review.reason);
  }
  if(!s||s.gate!==gate||current.partial||!['hg1','hg2'].includes(current.kind)){
    card.append(make('p',ui('ui.no_matching_signing_details_in_the'),'notice'));
  }else{
    line(card,ui('ui.signing_target_sha'),s.subject_sha256);
    line(card,ui('ui.key_registration'),s.owner_status);line(card,ui('ui.owner'),s.owner_fingerprint);
    line(card,ui('ui.repository'),s.repo);line(card,ui('ui.guidance'),s.note);
    for(const [key,name] of [['approve_cmd',ui('ui.approve')],['reject_cmd',ui('ui.return_for_revision')]]){
      if(key==='approve_cmd'&&current.review?.allowed!==true)continue;
      const cmd=s[key];card.append(make('h3',name));
      if(!cmd || s.incomplete){card.append(make('p',ui('ui.no_complete_command_available')));continue;}
      card.append(make('pre',cmd),toggle(name+ui('ui.copy_command'),async e=>{
        const btn=e.currentTarget;
        try{
          const [latest,checked]=await Promise.all([read('state'),read('dossier/'+current.kind)]);
          if(checked.summary?.digest!==m.digest)throw Error();
          if(latest.dossier_index?.[current.kind]?.digest!==m.digest||latest.signing?.[key]!==cmd||
             latest.signing?.gate!==gate||latest.signing.incomplete)throw Error();
          await navigator.clipboard.writeText(cmd);btn.textContent=ui('ui.copied');
        }catch{btn.textContent=ui('ui.could_not_copy_check_the_target')}
      }));
    }
  }
  output.append(card);
}
function viewStateFor(kind){
  const phase=state.states?.[kind];
  const names=new Map([['frozen',ui('ui.specification_frozen')],['rejected',ui('ui.returned_for_revision_label')],
    ['approved_pending_merge',ui('ui.approved_awaiting_merge')],['blocked',ui('ui.on_hold_label')],['vetoed',ui('ui.approval_unavailable')],
    ['EXPLORATION_BLOCKED',ui('ui.search_stopped')],['BLOCKED_LAYER0',ui('ui.mandatory_conditions_not_met')],
    ['BLOCKED_PENDING_CHECKS',ui('ui.required_checks_incomplete')],['BLOCKED_REVIEWER',ui('ui.reviewer_objections')]]);
  return names.has(phase) ? names.get(phase)+ui('ui.document_reflects_the_review_date') : ui('ui.at_issue')+current.reader.status;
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
      current=doc;state=view;
      const lang=doc.reader?.language;
      $('docLanguage').textContent=['ja','en'].includes(lang)
        ? ui('ui.document_language', lang==='ja'?'日本語':'English') : ui('ui.original_language');selected.clear();compare=false;
      $('role').length=1;
      for(const role of new Set((doc.issues||[]).map(x=>x.role))) $('role').add(new Option(label(role),role));
      $('project').textContent=[doc.project,doc.epoch?'Epoch '+doc.epoch:'',doc.commit?.slice(0,12)].filter(Boolean).join('   /   ');
      $('phase').textContent=kind==='hg1'&&['READY_WITH_ASSUMPTIONS','READY_TO_FREEZE','ready_for_review','awaiting_human_signature'].includes(view.states?.hg1)?ui('ui.awaiting_human_decision_label'):view.states?.[kind==='hg1'?'hg1':'hg2']||ui('ui.read_only');
    }
    if(current.reader && !current.partial){
      const stage=viewStateFor(current.kind);
      $('phase').textContent=stage;
    }
    if(current.partial)$('notice').textContent=ui('ui.partial_legacy_progress_record_consult_the');
    for(const btn of tabs){
      const k=btn.dataset.panel;btn.hidden=(k==='audit'&&!current.reader)||['issues','owners'].includes(k)&&!Array.isArray(current[k]);
      if(k==='issues'||k==='owners')btn.textContent=(k==='issues'?ui('ui.major_objections'):ui('ui.assumptions'))+' '+(current[k]?.length??0);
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
    $('notice').textContent=e.message==='403'?ui('ui.authentication_required_reopen_from_the_dashboard'):ui('ui.dossier_unavailable_updated_or_unverifiable_check');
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
      $('notice').textContent=ui('ui.new_version_available_you_are_reading');
      $('notice').append(toggle(ui('ui.reload'),()=>{current=null;show()}));
    }else if(old.reader && !old.partial){
      state=next;
      $('phase').textContent=viewStateFor(old.kind);
    }
  }catch{ /* preserve scroll, selection and open details while offline */ }
},15000);
show();
