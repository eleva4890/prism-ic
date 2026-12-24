"""Local, ephemeral development console. No project filesystem or command API."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import sys
from threading import Lock, Thread
from uuid import UUID

from prism_core.canonical import commit_sha
from prism_core.hg1 import MODES

from .dashboard_view import INVALID, empty, project, snapshot
from .documents import parse_json, parse_metadata

STATIC = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'),
          '/app.css': ('app.css', 'text/css')}
AGENT_STATES = ('queued', 'running', 'waiting_for_child', 'paused', 'retrying', 'completed', 'failed', 'cancelled')


def _send(message):
    print(json.dumps(message, ensure_ascii=True), flush=True)


class Monitor:
    def __init__(self, mode, report=None, send=None):
        self.mode = mode
        self.report = report
        self.send = send
        self.view = empty(mode)
        self.lock = Lock()
        self.agents: dict[int, dict] = {}
        self.workers: dict[str, dict] = {}
        self.receipts: dict[str, str] = {}
        self.usage: dict | None = None

    def observe(self, event):
        with self.lock:
            kind = event['type']
            if kind == 'receipt':
                key, state = event['id'], event['state']
                if key in self.receipts and state in ('queued', 'forwarded', 'expired', 'rejected'):
                    self.receipts[key] = state
            elif kind == 'worker':
                key, role, state = event.get('id'), event.get('role'), event.get('state')
                if (not isinstance(key, str) or len(key) != 36 or role not in ('prism-architect', 'prism-builder', 'prism-reviewer')
                        or state not in ('blocked', 'running', 'completed', 'failed')):
                    return
                try:
                    if str(UUID(key, version=4)) != key:
                        return
                except ValueError:
                    return
                self.workers[key] = dict(id=key[:8], role=role.removeprefix('prism-'), state=state)
                if len(self.workers) > 32:
                    finished = next((k for k, row in self.workers.items() if row['state'] != 'running'), key)
                    del self.workers[finished]
            elif kind == 'agent':
                n, role, state = event['number'], event['role'], event['state']
                if (type(n) is int and n > 0 and type(event['run']) is int and role in ('Architect', 'Builder', 'Reviewer', 'Agent')
                        and state in AGENT_STATES and type(event['attempt']) is int):
                    self.agents[n] = dict(number=n, run=event['run'], role=role, state=state, attempt=event['attempt'])
                    if len(self.agents) > 32:
                        del self.agents[next(iter(self.agents))]
            elif kind == 'budget' and type(event['run']) is int:
                rows = [row for row in event['rows'] if set(row) == {'metric', 'value', 'limit', 'kind'}
                        and row['metric'] in ('tokens', 'costUsd', 'durationMs', 'agentLaunches')
                        and row['kind'] in ('soft', 'hard')
                        and all(type(row[k]) in (int, float) and 0 <= row[k] < 2**53 for k in ('value', 'limit'))]
                self.usage = dict(run=event['run'], rows=rows[:8]) if rows else None
            elif kind == 'checkpoint_status' and self.mode == 'undine':
                if (event['status'] in ('ready_for_checkpoint', 'awaiting_human_signature')
                        and event.get('approval_mode') in MODES.values()):
                    self.view = {**empty(self.mode, 'pi'), 'profile': 'undine', 'commit': commit_sha(event['commit']),
                                 'approval_mode': event['approval_mode'],
                                 'states': {'hg1': event['status']}}
            elif kind == 'report':
                try:
                    self.view = project(self.mode, event['report'], live=True)
                except INVALID:
                    self.view = empty(self.mode, 'invalid')

    def state(self):
        view = snapshot(self.mode, self.report) if self.report else self.view
        with self.lock:
            return {**view,
                    'agents': list(self.agents.values()) or view.get('agents', []),
                    'workers': list(self.workers.values()) or view.get('workers', []),
                    'usage': self.usage, 'chat': self.send is not None,
                    'receipts': self.receipts.copy()}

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
                         "connect-src 'self'; frame-src http://127.0.0.1:* http://localhost:*; "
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
            return self._reply(200, (Path(__file__).with_name('dashboard_assets') / name).read_bytes(), mime)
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
            if len(line) > 65536:
                break
            # Only workflow accounting permits fractional numbers (USD and elapsed time).
            event = parse_metadata(line)
            server.monitor.observe(event if event.get('type') == 'budget' else parse_json(line))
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


def serve(args):
    monitor = Monitor(args.mode, args.report, _send if args.pi else None)
    queue_path = getattr(args, 'instruction_queue', None)
    if not args.pi and queue_path is not None:
        monitor.send = queue_sender(queue_path, monitor)
    with Server(monitor) as server:
        url = server.origin + '/#' + server.token
        if args.pi:
            _send({'type': 'ready', 'url': url})
            Thread(target=_receive, args=(server,), daemon=True).start()
        else:
            print(url, flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
    return 0
