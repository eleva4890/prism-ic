"""Local, ephemeral development console. No project filesystem or command API."""
from html import escape
from .i18n import LANGUAGES, catalog, language, tr
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import sys
from threading import Lock, Thread
from uuid import UUID
import webbrowser

from prism_core.canonical import commit_sha
from prism_core.hg1 import MODES

from .dashboard_documents import KINDS, document
from .dashboard_view import INVALID, empty, project, snapshot
from .documents import load_json, parse_json, parse_metadata
from .progress import resolve_default_progress_path
from .scaffold import read_declaration

STATIC = {'/locale.js': ('locale.js', 'text/javascript'), '/dossier': ('dossier.html', 'text/html'), '/dossier.js': ('dossier.js', 'text/javascript'),
          '/dossier.css': ('dossier.css', 'text/css'),
          '/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'),
          '/app.css': ('app.css', 'text/css')}
AGENT_STATES = ('queued', 'running', 'waiting_for_child', 'paused', 'retrying', 'completed', 'failed', 'cancelled')


def _send(message):
    print(json.dumps(message, ensure_ascii=True), flush=True)


def _read_chip_meta(root: Path | None) -> dict:
    """Read chip display name and declared Work list read-only (never executes chip code)."""
    if root is None or not root.is_dir():
        return {}
    meta: dict = {}
    contract = root / 'governance' / 'contract.json'
    if contract.is_file():
        try:
            doc = load_json(contract)
            if isinstance(doc, dict):
                name = doc.get('chip_name') or doc.get('project')
                if isinstance(name, str) and name.strip():
                    meta['project'] = name.strip()[:120]
        except INVALID:
            pass
    if 'project' not in meta and root.name:
        meta['project'] = root.name[:120]
    plan = root / 'governance' / 'plan.json'
    if plan.is_file():
        try:
            p_doc = load_json(plan)
            if isinstance(p_doc, dict):
                dag = p_doc.get('dag')
                if isinstance(dag, dict) and isinstance(dag.get('work_nodes'), list) and dag['work_nodes']:
                    meta['work_nodes'] = [str(w)[:40] for w in dag['work_nodes'][:12]]
        except INVALID:
            pass
    return meta


class Monitor:
    def __init__(self, mode, report=None, send=None, *, demo=False, project_meta=None):
        self.mode = mode
        self.report = report
        self.send = send
        self.demo = bool(demo)
        self.project_meta = dict(project_meta or {})
        self.has_live_view = False
        self.view = (
            empty(mode, 'waiting')
            if self.demo
            else empty(
                mode,
                'empty',
                project=self.project_meta.get('project'),
                work_nodes=self.project_meta.get('work_nodes'),
                work_waves=self.project_meta.get('work_waves'),
            )
        )
        self.lock = Lock()
        self.agents: dict[int, dict] = {}
        self.workers: dict[str, dict] = {}
        self.receipts: dict[str, str] = {}
        self.usage: dict | None = None
        self.planning_activity: dict | None = None

    def observe(self, event):
        with self.lock:
            kind = event['type']
            if kind == 'receipt':
                key, state = event['id'], event['state']
                if key in self.receipts and state in ('queued', 'forwarded', 'expired', 'rejected'):
                    self.receipts[key] = state
            elif kind == 'worker':
                key, role, state = event.get('id'), event.get('role'), event.get('state')
                allowed_worker_roles = (
                    'prism-architect', 'prism-builder', 'prism-reviewer',
                    'prism-planner', 'prism-challenger', 'prism-critic',
                )
                if (not isinstance(key, str) or len(key) != 36 or role not in allowed_worker_roles
                        or state not in ('blocked', 'running', 'completed', 'failed')):
                    return
                try:
                    if str(UUID(key, version=4)) != key:
                        return
                except ValueError:
                    return
                w_row = dict(id=key[:8], role=role.removeprefix('prism-'), state=state)
                if isinstance(event.get('node'), str) and event['node']:
                    w_row['node'] = event['node'][:40]
                if isinstance(event.get('model'), str) and event['model']:
                    w_row['model'] = event['model'][:64]
                if isinstance(event.get('vendor'), str) and event['vendor']:
                    w_row['vendor'] = event['vendor'][:32]
                self.workers[key] = w_row
                if len(self.workers) > 32:
                    finished = next((k for k, row in self.workers.items() if row['state'] != 'running'), key)
                    del self.workers[finished]
            elif kind == 'agent':
                n, role, state = event['number'], event['role'], event['state']
                allowed_agent_roles = ('Architect', 'Builder', 'Reviewer', 'Planner', 'Challenger', 'Critic', 'Agent')
                if (type(n) is int and n > 0 and type(event['run']) is int and role in allowed_agent_roles
                        and state in AGENT_STATES and type(event['attempt']) is int):
                    a_row = dict(number=n, run=event['run'], role=role, state=state, attempt=event['attempt'])
                    if isinstance(event.get('node'), str) and event['node']:
                        a_row['node'] = event['node'][:40]
                    self.agents[n] = a_row
                    if len(self.agents) > 32:
                        del self.agents[next(iter(self.agents))]
            elif kind == 'planning_activity':
                pa: dict = {
                    'active': event.get('active') is True,
                    'label': str(event.get('label') or '検査と見本を作成中')[:80],
                    'branch': str(event.get('branch') or '')[:64],
                    'commits': event['commits'] if type(event.get('commits')) is int and event['commits'] >= 0 else 0,
                    'changed_files': event['changed_files'] if type(event.get('changed_files')) is int and event['changed_files'] >= 0 else 0,
                }
                if type(event.get('started_at_ms')) is int and 0 <= event['started_at_ms'] < 2**53:
                    pa['started_at_ms'] = event['started_at_ms']
                if isinstance(event.get('last_tool'), str) and event['last_tool']:
                    pa['last_tool'] = event['last_tool'][:48]
                self.planning_activity = pa
            elif kind == 'budget' and type(event['run']) is int:
                rows = [row for row in event['rows'] if set(row) == {'metric', 'value', 'limit', 'kind'}
                        and row['metric'] in ('tokens', 'costUsd', 'durationMs', 'agentLaunches')
                        and row['kind'] in ('soft', 'hard')
                        and all(type(row[k]) in (int, float) and 0 <= row[k] < 2**53 for k in ('value', 'limit'))]
                self.usage = dict(run=event['run'], rows=rows[:8]) if rows else None
            elif kind == 'checkpoint_status' and self.mode in ('undine', 'chip'):
                if (event['status'] in ('ready_for_checkpoint', 'awaiting_human_signature')
                        and event.get('approval_mode') in MODES.values()):
                    self.has_live_view = True
                    self.view = {**empty(self.mode, 'pi'), 'profile': self.mode, 'commit': commit_sha(event['commit']),
                                 'approval_mode': event['approval_mode'],
                                 'states': {'hg1': event['status']}}
            elif kind == 'report':
                self.has_live_view = True
                try:
                    self.view = project(self.mode, event['report'], live=True)
                except INVALID:
                    self.view = empty(self.mode, 'invalid')

    def state(self):
        if self.report is not None and not self.has_live_view:
            view = snapshot(self.mode, self.report, project_meta=self.project_meta)
        else:
            view = self.view
            # A standalone dossier publisher can finish after the last Pi event.
            # Never combine identities or replace a newer observation with an older one.
            if self.report and view.get('commit') and view.get('epoch') and view.get('updated_utc'):
                saved = snapshot(self.mode, self.report)
                if (saved.get('dossier_index') and saved.get('updated_utc', '') >= view['updated_utc']
                        and all(view.get(k) == saved.get(k) for k in ('project', 'commit', 'epoch'))):
                    view = saved
        with self.lock:
            out = {**view,
                   'agents': view.get('agents') or list(self.agents.values()),
                   'workers': view.get('workers') or list(self.workers.values()),
                   'usage': self.usage, 'chat': self.send is not None,
                   'receipts': self.receipts.copy()}
            if self.planning_activity is not None and 'planning_activity' not in out:
                out['planning_activity'] = self.planning_activity
            return out

    def instruction(self, message):
        text = message.get('text')
        if (set(message) != {'text'} or not isinstance(text, str) or not 0 < len(text.strip()) <= 1000
                or len(text) > 1000 or any(ord(c) < 32 and c != '\n' for c in text)):
            return 400, {}
        with self.lock:
            if self.send is None:
                return 409, {}
            if sum(v in ('sending', 'queued') for v in self.receipts.values()) >= 8:
                return 429, {}
            if len(self.receipts) >= 40:
                del self.receipts[next(k for k, v in self.receipts.items() if v not in ('sending', 'queued'))]
            key = token_urlsafe(12)
            self.receipts[key] = 'sending'
        try:
            self.send(dict(type='instruction', id=key, text=text.strip()))
        except OSError:
            with self.lock:
                self.receipts[key] = 'rejected'
            return 503, {}
        return 202, {'id': key}


class Server(ThreadingHTTPServer):
    def __init__(self, monitor):
        super().__init__(('127.0.0.1', 0), Handler)
        self.monitor = monitor
        self.language = language()
        self.token = token_urlsafe(32)
        self.host = f'127.0.0.1:{self.server_port}'
        self.origin = 'http://' + self.host

    def handle_error(self, request, client_address):
        # A disconnected client must not dump exception context into a Pi session.
        pass


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 5

    def log_message(self, *args):
        pass

    def _reply(self, status, data=None, mime='application/json'):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src data:; frame-src http://127.0.0.1:* http://localhost:*; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        token = self.headers.get('X-Prism-Session', '')
        return (self.headers.get_all('Host') == [self.server.host] and token.isascii()
                and compare_digest(token, self.server.token))

    def do_GET(self):
        if self.headers.get_all('Host') != [self.server.host]:
            return self._reply(403)
        if self.path in STATIC:
            name, mime = STATIC[self.path]
            asset = (Path(__file__).with_name('dashboard_assets') / name).read_bytes()
            if mime == 'text/html':
                messages = {lang: {k: v for k, v in catalog(lang).items() if k.startswith('ui.')} for lang in LANGUAGES}
                markup = asset.decode().replace('<html lang="ja">', f'<html lang="{self.server.language}">')
                asset = markup.replace('name="prism-locales" content=""',
                                      'name="prism-locales" content="' + escape(json.dumps(messages,ensure_ascii=False)) + '"').encode()
            return self._reply(200, asset, mime)
        if self.path in ('/api/dossier/' + k for k in KINDS):
            if not self._allowed():
                return self._reply(403)
            monitor = self.server.monitor
            try:
                data = document(monitor.report, monitor.state(), self.path.rsplit('/', 1)[1])
            except INVALID:
                data = None
            return self._reply(200, data) if data else self._reply(404)
        if self.path != '/api/state':
            return self._reply(404)
        if not self._allowed():
            return self._reply(403)
        return self._reply(200, self.server.monitor.state())

    def do_POST(self):
        if self.path != '/api/instructions':
            return self._reply(404)
        if not self._allowed() or self.headers.get_all('Origin') != [self.server.origin]:
            return self._reply(403)
        if (self.headers.get_content_type() != 'application/json' or 'Transfer-Encoding' in self.headers
                or len(self.headers.get_all('Content-Length', [])) != 1):
            return self._reply(400)
        try:
            length = int(self.headers['Content-Length'])
            if not 0 < length <= 8192:
                return self._reply(413)
            data = parse_json(self.rfile.read(length))
        except INVALID:
            return self._reply(400)
        return self._reply(*self.server.monitor.instruction(data))


def _receive(server):
    try:
        for line in sys.stdin.buffer:
            if len(line) > 131072:
                break
            # Workflow accounting and display-only chip-progress telemetry permit bounded floats.
            event = parse_metadata(line)
            is_chip_prog = (
                event.get('type') == 'report'
                and isinstance(event.get('report'), dict)
                and event['report'].get('schema') == 'prism.chip-progress/v1'
            )
            server.monitor.observe(event if (event.get('type') == 'budget' or is_chip_prog) else parse_json(line))
    except INVALID:
        pass
    finally:
        server.shutdown()


def queue_sender(path: Path, monitor: Monitor):
    """Persist standalone dashboard instructions to a local JSONL queue and mark receipt forwarded."""
    queue_path = Path(path)

    def _enqueue(message):
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        raw_text = message['text']
        role = 'main'
        if raw_text.startswith('[To: ') and ']' in raw_text:
            head, rest = raw_text[5:].split(']', 1)
            if head.strip():
                role = head.strip()[:40]
                raw_text = rest.strip() or raw_text
        record = {
            'id': message['id'],
            'role': role,
            'text': raw_text,
            'ts_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        }
        with queue_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
        monitor.observe({'type': 'receipt', 'id': message['id'], 'state': 'forwarded'})

    return _enqueue


def _resolve_mode_and_report(args):
    root = getattr(args, 'root', None)
    demo = bool(getattr(args, 'demo', False))
    mode = getattr(args, 'mode', None)
    report = getattr(args, 'report', None)

    probe_root = root
    if probe_root is None and not demo:
        cwd = Path.cwd()
        if (cwd / 'prism.json').is_file() or (cwd / 'governance' / 'project.json').is_file():
            probe_root = cwd

    if mode is None:
        if demo:
            mode = 'undine'
        elif probe_root is not None:
            try:
                cfg = read_declaration(probe_root)
                mode = cfg['mode']
            except INVALID as exc:
                raise ValueError('could not detect mode from prism.json; pass --mode mock|undine|chip') from exc
        else:
            raise ValueError('pass --mode mock|undine|chip, --root <chip>, or --demo')

    project_meta = _read_chip_meta(probe_root) if (probe_root is not None and not demo) else {}
    if report is None and not demo and probe_root is not None:
        auto_path = resolve_default_progress_path(probe_root)
        if auto_path is not None:
            report = auto_path
    return mode, report, demo, project_meta


def _format_banner(url: str, view: dict, *, demo: bool) -> str:
    title = view.get('project') or (tr('terminal.demo') if demo else view.get('mode', 'chip'))
    commit = (view.get('commit') or '')[:7]
    ts = view.get('updated_utc') or ''
    if ts and 'T' in ts:
        ts = ts.split('T', 1)[1].rstrip('Z')[:5] + ' UTC'
    meta_parts = [p for p in (commit, tr('terminal.time', ts=ts) if ts else '') if p]
    meta_suffix = f'（{"、".join(meta_parts)}）' if meta_parts else tr('terminal.waiting_for_a_record')
    return '\n'.join([
        tr('terminal.title', title=title, suffix=meta_suffix),
        tr('terminal.url', url=url),
        tr('terminal.the_url_grants_access_do_not'),
        tr('terminal.on_wsl_open_the_url_in'),
        tr('terminal.stop_with_ctrl_c'),
    ])


def serve(args):
    mode, report, demo, project_meta = _resolve_mode_and_report(args)
    monitor = Monitor(mode, report, _send if args.pi else None, demo=demo, project_meta=project_meta)
    queue_path = getattr(args, 'instruction_queue', None)
    if not args.pi and queue_path is not None:
        monitor.send = queue_sender(queue_path, monitor)
    with Server(monitor) as server:
        url = server.origin + '/#' + server.token
        if args.pi:
            _send({'type': 'ready', 'url': url})
            Thread(target=_receive, args=(server,), daemon=True).start()
        else:
            print(_format_banner(url, monitor.state(), demo=demo), flush=True)
            if getattr(args, 'open', False):
                opened = False
                try:
                    opened = bool(webbrowser.open(url))
                except Exception:
                    opened = False
                if not opened:
                    print(tr('terminal.open_the_url_manually_the_default'), flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
    return 0
