"""Give local post-freeze verifier processes no view of operator homes, ledgers, or network."""
import os
from pathlib import Path
import shutil
import sys

SANDBOX_ROOT = '/tmp/prism-sandbox'


def isolate(cmd, scratch, tc):
    tool = shutil.which('bwrap')
    if not tool or not os.path.isabs(tool):
        raise ValueError('formal local verification requires bubblewrap and Linux user namespaces')
    args = [tool, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
    for directory in ('/usr', '/bin', '/lib', '/lib64', '/etc/ld.so.cache', '/etc/fonts'):
        if Path(directory).exists():
            args += ['--ro-bind', directory, directory]
    # Only the resolved toolchain roots. Never bind the parent checkout or the host PATH.
    dirs = {sys.prefix, sys.base_prefix}
    executable = Path(sys.executable)
    # uv environments may point at a minor-version alias as well as the real prefix.
    while executable.is_symlink():
        target = executable.readlink()
        executable = target if target.is_absolute() else executable.parent/target
        if executable.parent.parent.resolve() == Path(sys.base_prefix).resolve():
            dirs.add(str(executable.parent.parent))
    if tc:
        dirs.update(tc.get('readonly_prefixes', []))
        dirs.update((tc.get('path') or '').split(os.pathsep))
        for name in ('PRISM_PDK_ROOT', 'PDK_ROOT', 'PYTHONPATH', 'LD_LIBRARY_PATH'):
            dirs.update(tc.get('env', {}).get(name, '').split(os.pathsep))
    for raw in sorted(dirs, key=lambda p: (len(p), p)):
        if not raw or not Path(raw).exists():
            continue
        path = Path(raw).resolve()
        if path == Path('/usr') or Path('/usr') in path.parents:
            continue
        home = Path.home().resolve()
        if (not Path(raw).is_absolute() or path in (Path('/'), Path('/tmp'), Path('/etc'), Path('/opt'))
                or path == home or path in home.parents or path.is_relative_to(home/'.prism')):
            raise ValueError('verification tools need a dedicated installation directory')
        args += ['--ro-bind', str(path), raw]
    scratch_str = str(scratch)
    args += ['--ro-bind', scratch_str, SANDBOX_ROOT]
    out = scratch / '.prism_artifacts'
    if out.is_dir() and not out.is_symlink():
        args += ['--bind', str(out), f'{SANDBOX_ROOT}/.prism_artifacts']
    prefix = scratch_str.rstrip('/') + '/'
    mapped_cmd = [
        SANDBOX_ROOT if arg == scratch_str else (
            f'{SANDBOX_ROOT}/{arg[len(prefix):]}' if arg.startswith(prefix) else arg
        )
        for arg in cmd
    ]
    return [*args, '--chdir', SANDBOX_ROOT, '--', *mapped_cmd]
