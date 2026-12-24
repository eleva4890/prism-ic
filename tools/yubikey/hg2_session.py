"""One-shot HG2 controller. The two protected launchers supply their own independent pins."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess as sp
import sys
from threading import Timer

import hg2_link
from prism_core import hg2
from prism_core.attestation import positive_id
from prism_core.canonical import canonical, commit_sha, digest, fields, hex_digest

BASE = '/opt/prism-hg2'
HELPERS = ('bridge', 'probe', 'windows', 'hg2_link', 'hg2_dialog', 'hg2_session')


def software():
    """Detect mixed Windows/Linux copies. The trusted launchers pin this value *before* importing code."""
    helpers = Path(__file__).resolve().parent
    library = Path(hg2.__file__).resolve().parents[1]
    files = {name+'.py': helpers/(name+'.py') for name in HELPERS}
    for package in ('prism_core', 'prism_runtime', 'adapters'):
        folder = library/package
        if folder.is_symlink() or not (folder/'__init__.py').is_file():
            raise ValueError('missing HG2 package')
        files.update({file.relative_to(library).as_posix(): file for file in folder.rglob('*.py')})
    if any(file.is_symlink() or not file.is_file() or file.resolve() != file for file in files.values()):
        raise ValueError('unsafe HG2 module')
    return digest({key: sha256(file.read_bytes()).hexdigest() for key, file in files.items()})


def binding(pin, decision=None):
    fields(pin, ('repo', 'repo_id', 'engine_sha', 'ci_sha', 'subject_sha256', 'software_sha256'), 'HG2 pins')
    positive_id(pin['repo_id'])
    hex_digest(pin['subject_sha256'], 'HG2 subject')
    if (pin['repo'] != 'eleva4890/prism-stage0-dac4'
            or commit_sha(pin['engine_sha']) == commit_sha(pin['ci_sha'])
            or pin['software_sha256'] != software()):
        raise ValueError('different HG2 installation')
    if decision is not None:
        hex_digest(decision, 'HG2 decision')
    return digest({'schema': 'prism.hg2-session/v1', 'pin': pin, 'decision_sha256': decision})


def check_candidate(pin, candidate, subject):
    if (pin['subject_sha256'] != subject
            or any(canonical(candidate[k]) != canonical(pin[k]) for k in ('repo', 'repo_id', 'engine_sha', 'ci_sha'))):
        raise ValueError('different pinned HG2 target')


def serve(pin, root, *, engine_root, originals, refresh, handler, decision=None):
    """Called by protected Linux code only. No UI-supplied paths, providers, subjects or results."""
    expected = binding(pin, decision)
    hg2_link.write(handler.outgoing, 'hg2-session', binding=expected)
    if hg2_link.read(handler.incoming, 'hg2-open', 'binding')['binding'] != expected:
        raise ValueError('different HG2 client')

    def current():
        material = refresh()
        candidate = material['candidate']
        check_candidate(pin, candidate, hg2.subject(candidate, material['build']))
        if binding(pin, decision) != expected:
            raise ValueError('changed HG2 installation')
        return material

    args = dict(engine_root=engine_root, originals=originals, refresh=current)
    if decision is None:
        return handler.record(root, pin['repo_id'], **args)
    report = hg2_link.preflight(root, pin['repo_id'], decision_sha256=decision, **args)
    # No file paths, signing data, ZIP bytes or transferable release token on this channel.
    hg2_link.write(handler.outgoing, 'hg2-checked', report=report)
    return report


def connect(proc, pin, decision=None):
    expected = binding(pin, decision)
    if hg2_link.read(proc.stdout, 'hg2-session', 'binding')['binding'] != expected:
        raise ValueError('different HG2 peer, subject or operation')
    hg2_link.write(proc.stdin, 'hg2-open', binding=expected)


def checked(proc, pin, decision):
    """Display-only receipt for an explicit preflight. Never consumed as evidence."""
    hex_digest(decision, 'HG2 decision')
    report = hg2_link.read(proc.stdout, 'hg2-checked', 'report')['report']
    fields(report, ('schema', 'decision_sha256', 'checked_at', 'subject_sha256', 'can_ship',
                    'archive_sha256', 'test_sha256', 'lvs_sha256'), 'HG2 preflight')
    positive_id(report['checked_at'])
    for key in ('archive_sha256', 'test_sha256', 'lvs_sha256'):
        hex_digest(report[key], key)
    if (report['schema'] != 'prism.hg2-preflight/v2' or report['decision_sha256'] != decision
            or report['subject_sha256'] != pin['subject_sha256'] or report['can_ship'] is not True
            or proc.wait(timeout=10) != 0 or proc.stdout.read(1)):
        raise ValueError('unconfirmed HG2 preflight')
    return report


def launch(pin, decision=None):
    """Windows entry for a sealed deployment. Never select a child by PATH, UI input or repo data."""
    if sys.platform != 'win32' or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise ValueError('requires the isolated Windows launcher')
    binding(pin, decision)
    command = [str(Path(os.environ['SystemRoot'])/'System32'/'wsl.exe'), '-d', 'PRISM', '-u', 'prism-gate',
               '--cd', BASE, '--exec', BASE+'/run']
    command.extend(['--review'] if decision is None else ['--preflight', decision])
    with sp.Popen(command, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL,
                  creationflags=getattr(sp, 'CREATE_NO_WINDOW', 0)) as proc:
        deadline = Timer(60 if decision is None else 900, proc.kill)
        deadline.start()
        try:
            connect(proc, pin, decision)
            if decision is not None:
                return checked(proc, pin, decision)
            deadline.cancel()
            import hg2_dialog
            return hg2_dialog.windows_review(proc, pin)
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()
