'use strict';
const $ = id => document.getElementById(id);
const make = (tag, text, cls) => {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (cls) element.className = cls;
  return element;
};
const token = location.hash.slice(1) || sessionStorage.getItem('prism');
if (location.hash) {
  sessionStorage.setItem('prism', token);
  history.replaceState(null, '', '/');
}
const WORK_BY_PROFILE = {
  mock: ['W_frontend', 'W_qualifier'],
  'dac4-tran/v1': ['W_dac'],
  'sensor-dc/v1': ['W_analog', 'W_digital'],
};
const INTEGRATION_BY_PROFILE = {
  mock: '統合・物理',
  'dac4-tran/v1': 'I_dac · 統合',
  'sensor-dc/v1': 'I_sensor · 統合',
};
const PROFILE_LABEL = {
  mock: 'Mock DAG · G1 → [W_frontend, W_qualifier] → A_budget_check / 統合 → HG2',
  'dac4-tran/v1': 'SKY130A DAC DAG · G1 → W_dac → A_budget_check / I_dac → HG2',
  'sensor-dc/v1': 'SG13G2 Sensor DAG · G1 → [W_analog, W_digital] → A_budget_check / I_sensor → HG2',
};
const NODE_INFO = {
  skeleton: ['G1', 'Walking Skeleton', 'L1 で仕様、入出力、テストベンチと初期予算を確認します。審査資料の生成だけでは HG1 を通過しません。'],
  hg1: ['Gate', 'HG1', '独立 CI の照合、本人の裁定、手動マージが必要です。チャットの指示は承認になりません。'],
  freeze: ['Lock', 'G1 Freeze', '承認したマージと外部記録を照合し、G1 を凍結して配下の Work ノードを解放（unlock）します。'],
  budget: ['Check', 'A_budget_check', '全 Work の収支を照合します。Pass で統合・物理ノードを解放（unlock）します。未測定の項目は未確定です。'],
  physical: ['Integ', '統合・物理', 'Work の出力（bind）と予算監査の Pass（unlock）を受けて、統合動作・全 PVT・DRC・LVS・PEX を検証します。'],
  hg2: ['Gate', 'HG2', '予算監査と統合・物理検証が合流する最終審査です。Ship 経路と NextEpoch（EDV）分岐を裁定します。'],
  tapeout: ['Ship', 'can_tapeout', '現行版は提出権限を発行しません。個別の Pass や HG1 から提出可否を推定しません。'],
  edv: ['Branch', 'EDV · 分岐', 'HG2 の NextEpoch 裁定から分岐する次世代知見抽出です。出荷許可は発行せず、次 Epoch の入力になります。'],
};
function dagSpec(profile) {
  const works = (view && Array.isArray(view.work_nodes) && view.work_nodes.length)
    ? view.work_nodes : (WORK_BY_PROFILE[profile] || WORK_BY_PROFILE['dac4-tran/v1']);
  const integTitle = (view && view.integration_label) || INTEGRATION_BY_PROFILE[profile] || '統合・物理';
  const nodes = [
    {id: 'skeleton', col: 1, row: 1, kind: NODE_INFO.skeleton[0], title: NODE_INFO.skeleton[1], info: NODE_INFO.skeleton[2]},
    {id: 'hg1', col: 2, row: 1, kind: NODE_INFO.hg1[0], title: NODE_INFO.hg1[1], info: NODE_INFO.hg1[2]},
    {id: 'freeze', col: 3, row: 1, kind: NODE_INFO.freeze[0], title: NODE_INFO.freeze[1], info: NODE_INFO.freeze[2]},
    ...works.map((name, idx) => ({
      id: 'work:' + name, workName: name, col: 4, row: idx + 1, kind: 'Work', title: name,
      info: name + ' を契約と全コーナー（L3）で検証します。G1 Freeze の unlock が前提で、単一ノードや公称条件の Pass は全体合格を示しません。',
    })),
    {id: 'budget', col: 5, row: 1, kind: NODE_INFO.budget[0], title: NODE_INFO.budget[1], info: NODE_INFO.budget[2]},
    {id: 'physical', col: 5, row: 2, kind: NODE_INFO.physical[0], title: integTitle, info: NODE_INFO.physical[2]},
    {id: 'hg2', col: 6, row: 1, kind: NODE_INFO.hg2[0], title: NODE_INFO.hg2[1], info: NODE_INFO.hg2[2]},
    {id: 'tapeout', col: 7, row: 1, kind: NODE_INFO.tapeout[0], title: NODE_INFO.tapeout[1], info: NODE_INFO.tapeout[2]},
    {id: 'edv', col: 7, row: 2, kind: NODE_INFO.edv[0], title: NODE_INFO.edv[1], info: NODE_INFO.edv[2]},
  ];
  const edges = [
    {from: 'skeleton', to: 'hg1', kind: 'bind'},
    {from: 'hg1', to: 'freeze', kind: 'unlock'},
    ...works.map(name => ({from: 'freeze', to: 'work:' + name, kind: 'unlock'})),
    ...works.map(name => ({from: 'work:' + name, to: 'budget', kind: 'bind'})),
    ...works.map(name => ({from: 'work:' + name, to: 'physical', kind: 'bind'})),
    {from: 'budget', to: 'physical', kind: 'unlock'},
    {from: 'budget', to: 'hg2', kind: 'bind'},
    {from: 'physical', to: 'hg2', kind: 'bind'},
    {from: 'hg2', to: 'tapeout', kind: 'unlock'},
    {from: 'hg2', to: 'edv', kind: 'branch'},
  ];
  return {nodes, edges, works};
}
const labels = {
  observed: '資料あり', ready_for_review: '審査準備済', blocked: '停止', pending_external_ci: 'CI 待ち',
  vetoed: '差し戻し', ready_for_checkpoint: '本人確認待ち', awaiting_human_signature: '署名待ち',
  approved_pending_merge: 'マージ待ち', rejected: '却下', frozen: '凍結済', work_released: '着手可',
  measured: '公称測定', receipt_matched: '記録照合', external_matched: '外部照合', Unverified: '未検証',
  Incomplete: '未完了', Pending: '保留', mock_draft: '草案', false: '提出不可',
  unfrozen: '未凍結', Stale: '要再検証', Valid: '有効',
  Pass: '合格', Fail: '不合格', READY_WITH_WAIVERS: 'Waiver 裁定待ち',
  READY_FOR_HUMAN: '人間裁定待ち', BLOCKED_REVIEWER: 'Reviewer 差戻', BLOCKED_LAYER0: 'CI 失格',
};
const metrics = {
  area_um2: ['面積', 'µm²'], power_uw: ['消費電力', 'µW'], noise_uv: ['雑音', 'µV'],
  i_tx_ua: ['送信電流', 'µA'], static_na: ['静止電流', 'nA'], static_nw: ['静的電力', 'nW'],
  idd_ua: ['電源電流', 'µA'], iq_ua: ['静止電流 (IQ)', 'µA'], power_nw_at_1320mv: ['電力 @ 1.32 V', 'nW'],
  tokens: ['トークン', 'tokens'], costUsd: ['費用', 'USD'], durationMs: ['経過時間', 'ms'], agentLaunches: ['起動数', '回'],
};
const bases = {
  reference: ['参考配分 / 全体上限', '同梱テンプレートの配分です。実プロジェクトの消費量は未取得です。'],
  allocation: ['配分 / 全体上限', '各ブロックに割り当てた値です。実測の消費率は未確定です。'],
  nominal: ['公称測定 / 配分', '静的な公称値のみ。未測定の面積やピーク電力は含みません。'],
  trial: ['単体測定 / 配分', '単一 Work の測定です。配分は同じ測定の BuildSpec がある場合のみ表示します。'],
  forecast: ['予測 / 全体上限', '未測定ブロックの見積もりを含みます。雑音は監査結果の RSS 値です。'],
  measured: ['全体実測 / 上限', '監査結果の集計値です。雑音は RSS で合成しています。'],
};
let view, selected, currentProfile, dagButtons = new Map(), currentDag = null, busy = false, sending = false, activeDossier = 'hg1';
const receipts = new Map();
const statuses = { sending: '送信中', queued: '次のターン待ち', forwarded: 'Pi に引き渡し済み',
  expired: '期限切れ', rejected: '受信拒否' };
const agentLabels = { running: '実行中', waiting_for_child: '子タスク待ち', queued: '待機中', failed: '失敗',
  completed: '完了', retrying: '再試行', paused: '一時停止', cancelled: '中止' };
function nodeState(node) {
  if (node.id === 'tapeout') return 'false';
  if (node.workName) {
    if (view.work && node.workName in view.work) return view.work[node.workName];
    if (view.basis === 'trial' && view.charts?.length === 1 && view.charts[0].label === node.workName) {
      return view.states.work;
    }
    if (currentDag.works.length === 1) return view.states.work;
    return undefined;
  }
  return view.states[node.id];
}
function drawEdges() {
  const container = $('route');
  const svg = container.querySelector('svg.dag-edges');
  if (!svg || !currentDag) return;
  const box = container.getBoundingClientRect();
  if (!box.width || !box.height) return;
  const w = Math.ceil(box.width), h = Math.ceil(box.height);
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.setAttribute('width', String(w));
  svg.setAttribute('height', String(h));
  const ns = 'http://www.w3.org/2000/svg';
  const defs = document.createElementNS(ns, 'defs');
  const addMarker = (id, color) => {
    const m = document.createElementNS(ns, 'marker');
    for (const [k, v] of Object.entries({id, viewBox: '0 0 10 10', refX: '8.5', refY: '5', markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse'})) {
      m.setAttribute(k, v);
    }
    const p = document.createElementNS(ns, 'path');
    p.setAttribute('d', 'M 0 1.5 L 9 5 L 0 8.5 z');
    p.setAttribute('fill', color);
    m.append(p);
    defs.append(m);
  };
  addMarker('arrow-bind', '#5eb9cc');
  addMarker('arrow-unlock', '#f59e0b');
  addMarker('arrow-branch', '#7dd3fc');
  addMarker('arrow-active', '#2dd4bf');
  svg.replaceChildren(defs);
  const vertical = window.matchMedia('(max-width: 780px)').matches;
  for (const edge of currentDag.edges) {
    const a = dagButtons.get(edge.from), b = dagButtons.get(edge.to);
    if (!a || !b) continue;
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    let x1, y1, x2, y2, d;
    const sameRow = Math.abs((ra.top + ra.height / 2) - (rb.top + rb.height / 2)) < 24;
    const sameCol = Math.abs((ra.left + ra.width / 2) - (rb.left + rb.width / 2)) < 24;
    if (!vertical && sameCol) {
      x1 = ra.left + ra.width / 2 - box.left;
      y1 = ra.bottom - box.top;
      x2 = rb.left + rb.width / 2 - box.left;
      y2 = rb.top - box.top;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
    } else if (vertical && sameRow) {
      x1 = ra.right - box.left;
      y1 = ra.top + ra.height / 2 - box.top;
      x2 = rb.left - box.left;
      y2 = rb.top + rb.height / 2 - box.top;
      d = `M ${x1} ${y1} L ${x2} ${y2}`;
    } else if (!vertical) {
      x1 = ra.right - box.left;
      y1 = ra.top + ra.height / 2 - box.top;
      x2 = rb.left - box.left;
      y2 = rb.top + rb.height / 2 - box.top;
      const mx = (x1 + x2) / 2;
      d = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
    } else {
      x1 = ra.left + ra.width / 2 - box.left;
      y1 = ra.bottom - box.top;
      x2 = rb.left + rb.width / 2 - box.left;
      y2 = rb.top - box.top;
      const my = (y1 + y2) / 2;
      d = `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`;
    }
    const active = selected === edge.from || selected === edge.to;
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', d);
    path.setAttribute('class', `dag-edge ${edge.kind}${active ? ' active' : ''}`);
    path.setAttribute('marker-end', `url(#arrow-${active ? 'active' : edge.kind})`);
    svg.append(path);
  }
}
function stages() {
  const profile = view.profile in WORK_BY_PROFILE ? view.profile : (view.mode === 'mock' ? 'mock' : 'dac4-tran/v1');
  const dagKey = profile + ':' + (view.work_nodes || []).join(',') + ':' + (view.integration_label || '');
  const container = $('route');
  if (currentProfile !== dagKey) {
    currentProfile = dagKey;
    currentDag = dagSpec(profile);
    dagButtons = new Map();
    container.replaceChildren();
    container.dataset.works = String(currentDag.works.length);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'dag-edges');
    svg.setAttribute('aria-hidden', 'true');
    container.append(svg);
    const layers = [
      ['phase0', ['skeleton', 'hg1', 'freeze']],
      ['works', currentDag.works.map(w => 'work:' + w)],
      ['checks', ['budget', 'physical']],
      ['final', ['hg2']],
      ['outcomes', ['tapeout', 'edv']],
    ];
    const byId = Object.fromEntries(currentDag.nodes.map(n => [n.id, n]));
    for (const [layerName, ids] of layers) {
      const group = make('div', null, 'dag-layer layer-' + layerName);
      for (const id of ids) {
        const node = byId[id];
        const button = make('button', null, 'dag-node');
        button.dataset.node = id;
        button.append(make('span', node.kind, 'kind'), make('strong', node.title), make('small'));
        button.onclick = () => { selected = id; stages(); };
        dagButtons.set(id, button);
        group.append(button);
      }
      container.append(group);
    }
  }
  $('dagProfile').textContent = (view && view.dag_label) || PROFILE_LABEL[profile] || 'Atomic Gate DAG';
  if (!dagButtons.has(selected)) {
    selected = currentDag.nodes[0].id;
  }
  const byId = Object.fromEntries(currentDag.nodes.map(n => [n.id, n]));
  for (const node of currentDag.nodes) {
    const button = dagButtons.get(node.id);
    const state = nodeState(node);
    let tone = '';
    if (!state || ['Unverified', 'unfrozen'].includes(state) || state.startsWith('0 /')) tone = '';
    else if (/Fail|blocked|rejected|vetoed|false/.test(state)) tone = 'bad';
    else if (['Valid', 'frozen', 'Pass', 'full · Pass'].includes(state)) tone = 'seen';
    else tone = 'pending';
    button.className = 'dag-node' + (tone ? ' ' + tone : '');
    button.setAttribute('aria-pressed', String(selected === node.id));
    button.lastChild.textContent = labels[state] || state || '未観測';
    if (selected === node.id) {
      $('stage').textContent = node.title;
      const up = currentDag.edges.filter(e => e.to === node.id).map(e => `${byId[e.from].title}(${e.kind})`);
      const down = currentDag.edges.filter(e => e.from === node.id).map(e => `${byId[e.to].title}(${e.kind})`);
      let detail = node.info;
      if (node.workName && view.screen) detail += ' 公称 ' + view.screen + ' · Work 全体は未検証。';
      if (node.id === 'physical' && view.pvt) detail += ' PVT 測定済み ' + view.pvt[0] + ' 件、未測定 ' + view.pvt[1] + ' 件。';
      const rel = [];
      if (up.length) rel.push('前提: ' + up.join('・'));
      if (down.length) rel.push('後続: ' + down.join('・'));
      $('explain').textContent = detail + (rel.length ? ' [' + rel.join(' / ') + ']' : '');
    }
  }
  requestAnimationFrame(drawEdges);
}
if (typeof ResizeObserver !== 'undefined') {
  new ResizeObserver(() => requestAnimationFrame(drawEdges)).observe($('route'));
}
window.addEventListener('resize', () => requestAnimationFrame(drawEdges));
function bar(ratio) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 500 16');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  const scale = 498 / Math.max(1.12, ratio * 1.025);
  const rect = (x, y, width, height, color) => {
    const r = document.createElementNS(svg.namespaceURI, 'rect');
    for (const [key, value] of Object.entries({x,y,width,height,fill:color,rx:Math.min(3,width/2)})) r.setAttribute(key, value);
    svg.append(r);
  };
  rect(0, 4, 500, 8, 'rgba(148,179,196,0.16)');
  rect(0, 4, scale * ratio, 8, ratio > 1 ? '#f87171' : '#2dd4bf');
  rect(scale, 1, 2, 14, '#bae6fd');
  return svg;
}
function drawChart(container, chart) {
  container.append(make('h3', chart.label));
  for (const {metric, value, limit, kind} of chart.rows) {
    const [label, unit] = metrics[metric] || [metric, ''];
    const row = make('div', null, 'metric');
    const ratio = value !== null && limit > 0 ? value / limit : null;
    const format = n => n.toLocaleString('ja-JP', { maximumFractionDigits: 8 }) + ' ' + unit;
    const actual = value === null ? '未測定' : format(value);
    const cap = limit === null ? '上限不明' : format(limit);
    const fraction = ratio === null ? '—' : (ratio * 100).toFixed(1) + '%';
    const over = limit !== null && value !== null && value > limit;
    row.append(make('span', label + (kind ? ' · ' + kind : '')), make('span', actual + ' / ' + cap, 'number'),
      make('b', over ? '超過 ' + fraction : fraction, over ? 'over' : ''));
    if (ratio !== null) row.append(bar(ratio));
    container.append(row);
  }
}
function charts() {
  const [name, hint] = bases[view.basis] || ['観測待ち', '予算を含むレポートを選択するとグラフが表示されます。'];
  $('basis').textContent = name;
  $('legend').textContent = hint;
  $('charts').replaceChildren();
  for (const chart of view.charts) drawChart($('charts'), chart);
  $('usage').replaceChildren();
  if (view.usage) drawChart($('usage'), {label: 'Run ' + view.usage.run + ' · 直近の予算通知', rows: view.usage.rows});
}
function controls() {
  $('text').disabled = !view?.chat || sending;
  $('count').textContent = $('text').value.length + ' / 1000';
  $('send').disabled = $('text').disabled || !$('text').value.trim();
}
function paint(data) {
  if (!view || view.commit !== data.commit || view.source !== data.source) {
    const profile = data.profile in WORK_BY_PROFILE ? data.profile : (data.mode === 'mock' ? 'mock' : 'dac4-tran/v1');
    const works = WORK_BY_PROFILE[profile] || WORK_BY_PROFILE['dac4-tran/v1'];
    const lastKey = Object.keys(data.states).at(-1) || 'skeleton';
    if (data.screen || data.basis === 'trial' || lastKey === 'work') {
      const targetWork = (data.basis === 'trial' && data.charts?.length === 1) ? data.charts[0].label : works[0];
      selected = 'work:' + targetWork;
    } else {
      selected = lastKey;
    }
  }
  view = data;
  const chipTitle = data.project || 'Atomic Gate';
  if ($('chipTitle')) $('chipTitle').textContent = chipTitle;
  document.title = data.project ? data.project + ' · PRISM' : 'PRISM · 開発モニター';
  $('mode').textContent = data.mode === 'mock' ? 'MOCK' : 'UNDINE';
  $('alert').hidden = data.source !== 'invalid';
  $('alert').textContent = 'レポートを読めません。形式、モード、対応する測定ファイルを確認してください。';
  const source = { waiting: 'レポート待ち', file: '指定ファイル', pi: 'Pi から受信', invalid: 'データ無効' };
  const method = data.approval_mode === 'strict' ? '　·　Strict / YubiKey' :
    data.approval_mode === 'trustful' ? '　·　trustful / 端末鍵' : '';
  $('origin').textContent = source[data.source] + (data.commit ? '　·　' + data.commit.slice(0, 12) : '') + method + '　·　観測のみ';
  $('origin').title = data.commit || '';
  $('bench').textContent = data.project ? data.project + '　·　' + data.profile :
    data.profile === 'dac4-tran/v1' ?
    (data.source === 'waiting' ? '参考　' : '') + 'DAC4　·　analog/tb_dac4' :
    data.profile === 'sensor-dc/v1' ? '温度センサー　·　DC sweep' : '対象ベンチ未接続';
  stages();
  charts();
  const workers = data.workers || [];
  const workerLabels = {blocked: '起動拒否', running: '実行中', failed: '中断', completed: '候補受領'};
  const active = workers.filter(w => w.state === 'running').length;
  $('workers').replaceChildren(make('strong', workers.length ? '隔離 Worker · 実行中 ' + active : 'Worker · 未観測'));
  for (const w of workers.slice(-6).reverse()) {
    const line = make('div', null, 'agent');
    line.append(make('strong', w.role), make('span', w.id), make('b', workerLabels[w.state]));
    $('workers').append(line);
  }
  $('agents').replaceChildren();
  if (!data.agents.length) $('agents').append(make('div', data.chat ? '状態イベントを待っています' : 'Pi に接続すると監視を開始します', 'blank'));
  for (const a of data.agents) {
    const line = make('div', null, 'agent');
    line.append(make('strong', 'Run ' + a.run + ' · ' + a.role + ' #' + a.number), make('span', '試行 ' + a.attempt), make('b', agentLabels[a.state]));
    $('agents').append(line);
  }
  $('chatState').textContent = data.chat ? 'Pi 接続中' : 'Pi 未接続';
  $('chatState').className = data.chat ? 'tag active' : 'tag';
  renderUndine(data);
  renderTrajectory(data);
  renderDossier(data);
  if (!receipts.size) $('messages').textContent = data.chat ?
    '次の Pi ターンに渡します。有効期限は 5 分です。送信内容は Pi の会話に残ります。' :
    'Pi で /prism-dashboard を実行し、表示された URL を開くと送信できます。';
  for (const [id, el] of receipts) el.textContent = statuses[data.receipts[id]] || '状態未確認';
  controls();
}
async function request(path, options = {}) {
  const response = await fetch('/api/' + path, { ...options, headers: { 'X-Prism-Session': token || '', 'Content-Type': 'application/json' },
    signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    paint(await request('state'));
    $('clock').textContent = new Date().toLocaleTimeString('ja-JP') + ' 取得';
  } catch {
    paint({mode: view?.mode, source: 'invalid', states: {}, charts: [], agents: [], receipts: {}, chat: false});
    $('mode').textContent = 'OFFLINE';
    $('clock').textContent = '切断';
    $('alert').textContent = '接続できません。起動時に表示された URL を開き直してください。';
  } finally { busy = false; }
}
$('text').oninput = controls;
document.querySelector('form').onsubmit = async event => {
  event.preventDefault();
  if ($('send').disabled) return;
  sending = true;
  controls();
  $('feedback').textContent = '';
  const text = $('text').value.trim();
  try {
    const {id} = await request('instructions', { method: 'POST', body: JSON.stringify({text}) });
    const item = make('div', text, 'message');
    const status = make('small', '送信中');
    item.append(status);
    if (!receipts.size) $('messages').replaceChildren();
    $('messages').append(item);
    receipts.set(id, status);
    if (receipts.size > 40) {
      receipts.delete(receipts.keys().next().value);
      $('messages').firstChild.remove();
    }
    $('messages').scrollTop = $('messages').scrollHeight;
    $('text').value = '';
    await refresh();
  } catch (e) {
    $('feedback').textContent = e.message === '429' ? '指示が 8 件待機中です。次のターンをお待ちください。' : '送信結果を確認できません。Pi の状態を確認してください。';
  } finally { sending = false; controls(); }
};
function renderUndine(data) {
  const link = $('undineLink');
  if (!link) return;
  const undine = data.undine_ui && data.undine_ui.readonly === true && data.undine_ui.url ? data.undine_ui : null;
  if (undine) {
    link.href = undine.url;
    link.className = 'undine-btn';
    link.removeAttribute('aria-disabled');
    link.textContent = (undine.label || 'Undine 読み取り専用 UI') + ' を開く ↗';
    if ($('undineTag')) { $('undineTag').textContent = 'Read-Only 接続可'; $('undineTag').className = 'tag active'; }
    if ($('undineNote')) $('undineNote').textContent = '編集禁止の読み取り専用モード（loopback）で接続されています。';
  } else {
    link.removeAttribute('href');
    link.className = 'undine-btn disabled';
    link.setAttribute('aria-disabled', 'true');
    link.textContent = '読み取り専用 UI は未起動';
    if ($('undineTag')) { $('undineTag').textContent = 'Undine'; $('undineTag').className = 'tag'; }
    if ($('undineNote')) $('undineNote').textContent = 'Undine 読み取り専用サーバー（--readonly）が起動されると、ここから安全に開けます。';
  }
}
function renderTrajectory(data) {
  const box = $('trajectory');
  if (!box) return;
  const items = Array.isArray(data.trajectory) ? data.trajectory : [];
  if ($('trajTag')) {
    $('trajTag').textContent = items.length ? 'Trajectory · ' + items.length + ' 件' : 'Trajectory';
    $('trajTag').className = items.length ? 'tag active' : 'tag';
  }
  box.replaceChildren();
  for (const item of items) {
    const out = item.outcome || '';
    const tone = /BLOCK|FAIL|REJECT/i.test(out) ? 'bad' : /ESCALATE|WARN|WAIT|PENDING/i.test(out) ? 'warn' : '';
    const card = make('div', null, 'traj-item' + (tone ? ' ' + tone : ''));
    const head = make('div', null, 'traj-head');
    head.append(make('span', item.role || 'System', 'traj-role'));
    if (item.model) head.append(make('span', item.model, 'traj-model'));
    if (out) head.append(make('span', out, 'traj-outcome' + (tone ? ' ' + tone : '')));
    if (item.ts) head.append(make('span', item.ts, 'traj-ts'));
    card.append(head);
    if (item.action) card.append(make('div', item.action, 'traj-action'));
    if (item.summary) card.append(make('div', item.summary, 'traj-summary'));
    box.append(card);
  }
}
function renderDossier(data) {
  const dossiers = data.dossiers || {};
  for (const btn of document.querySelectorAll('.tab-btn')) {
    const key = btn.dataset.dossier;
    btn.setAttribute('aria-selected', String(key === activeDossier));
    btn.disabled = !(key in dossiers);
  }
  const body = $('dossierBody');
  if (body) body.textContent = dossiers[activeDossier] || 'このゲートの Dossier は未生成です。';
  const sign = data.signing || null;
  if ($('signMode')) {
    $('signMode').textContent = sign?.mode || (data.approval_mode === 'strict' ? 'Strict / YubiKey' : data.approval_mode || '—');
  }
  if ($('signMeta')) {
    if (sign) {
      const rows = [];
      if (sign.gate) rows.push('Gate: ' + sign.gate);
      if (sign.repo) rows.push('Repo: ' + sign.repo + (sign.repo_id ? ' (ID ' + sign.repo_id + ')' : ''));
      if (sign.subject_sha256) rows.push('Subject SHA-256: ' + sign.subject_sha256);
      $('signMeta').textContent = rows.join('\n') || '署名情報を待機中';
    } else {
      $('signMeta').textContent = '署名対象のゲート情報が届くとここに表示されます。';
    }
  }
  if ($('approveCmd')) {
    $('approveCmd').textContent = sign?.approve_cmd || '—';
    $('copyApprove').disabled = !sign?.approve_cmd;
  }
  if ($('rejectCmd')) {
    $('rejectCmd').textContent = sign?.reject_cmd || '—';
    $('copyReject').disabled = !sign?.reject_cmd;
  }
  if ($('signNote') && sign?.note) {
    $('signNote').textContent = sign.note;
  }
}
for (const btn of document.querySelectorAll('.tab-btn')) {
  btn.onclick = () => { activeDossier = btn.dataset.dossier; if (view) renderDossier(view); };
}
function bindCopy(btnId, preId) {
  const btn = $(btnId);
  if (!btn) return;
  btn.onclick = async () => {
    const text = $(preId)?.textContent || '';
    if (!text || text === '—') return;
    try {
      await navigator.clipboard.writeText(text);
      const prev = btn.textContent;
      btn.textContent = 'コピーしました';
      setTimeout(() => { btn.textContent = prev; }, 1400);
    } catch (_) {}
  };
}
bindCopy('copyApprove', 'approveCmd');
bindCopy('copyReject', 'rejectCmd');
$('refresh').onclick = refresh;
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 2500);
refresh();
