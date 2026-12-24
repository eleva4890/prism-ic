"""Clean-room Lean build, theorem inventory and axiom audit shared by every proof package."""
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory


def check(ok, message):
    if not ok:
        raise ValueError(message)


def audit(text, name, theorems):
    lines = text.splitlines()
    check(len(lines) == len(theorems), 'incomplete axiom inventory')
    for theorem, line in zip(theorems, lines, strict=True):
        match = re.fullmatch(rf"'{name}\.(\w+)' (?:does not depend on any axioms|depends on axioms: \[([^]]+)\])", line)
        check(match and match[1] == theorem, f'unexpected theorem output for {theorem}: {line}')
        if match and match[2]:
            check(set(match[2].split(', ')) <= {'propext', 'Classical.choice', 'Quot.sound'}, line)
        print(line)


@contextmanager
def build(source, name, theorems):
    """Yield the executable built from the audited sources in an empty directory."""
    with TemporaryDirectory(prefix='prism-lean-') as tmp:
        cwd = Path(tmp)
        for item in ('lean-toolchain', 'lakefile.toml', 'lake-manifest.json', f'{name}.lean', 'Main.lean', 'Audit.lean'):
            path = source/item
            if path.suffix == '.lean':
                check(not re.search(r'\b(sorry|admit|sorryAx|axiom|native_decide)\b', path.read_text()), item)
            shutil.copyfile(path, cwd/item)
        check((cwd/'lean-toolchain').read_text().strip() == 'leanprover/lean4:v4.14.0', 'wrong toolchain')
        version = subprocess.check_output(['lean', '--version'], cwd=cwd, text=True).strip()
        check('version 4.14.0,' in version and '410fab728470' in version, version)
        print(version, flush=True)
        subprocess.run(['lake', 'build'], cwd=cwd, check=True)
        audit(subprocess.check_output(['lake', 'env', 'lean', 'Audit.lean'], cwd=cwd, text=True), name, theorems)
        yield cwd/'.lake/build/bin'/name.lower()
