#!/usr/bin/env python3
"""Zero-dependency parallel unittest runner for PRISM test suites."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor, as_completed
from io import StringIO
import os
from pathlib import Path
import sys
from time import monotonic
import unittest

SPLIT_FILES = frozenset({
    'test_eco.py',
    'test_hg1.py',
    'test_hg2.py',
    'test_hg2_ceremony.py',
    'test_search.py',
    'test_trustful.py',
    'test_undine_ci.py',
    'test_undine_work.py',
})


def _discover_methods(path: Path) -> list[tuple[str, list[str]]] | None:
    """Return [(ClassName, [test_method, ...])] if safely splittable, else None."""
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    groups: list[tuple[str, list[str]]] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = []
        for base in node.bases:
            if isinstance(base, ast.Name):
                bases.append(base.id)
            elif isinstance(base, ast.Attribute):
                bases.append(base.attr)
            else:
                return None
        if not bases or not all(name == 'TestCase' for name in bases):
            # Inherited test classes may pull test_* methods from parent classes.
            if any(isinstance(item, ast.FunctionDef) and item.name.startswith('test_') for item in node.body):
                return None
            continue
        methods = [
            item.name
            for item in node.body
            if isinstance(item, ast.FunctionDef) and item.name.startswith('test_')
        ]
        if methods:
            groups.append((node.name, methods))
    return groups if groups else None


def _plan_tasks(
    files: list[Path],
    workers: int,
    granularity: str,
) -> list[tuple[int, str, str, list[str] | None]]:
    """Build (priority, label, file_str, test_names_or_None) tasks in LPT order."""
    tasks: list[tuple[int, str, str, list[str] | None]] = []
    force_split = granularity == 'auto' and len(files) < workers
    for path in files:
        should_split = granularity == 'auto' and (path.name in SPLIT_FILES or force_split)
        groups = _discover_methods(path) if should_split else None
        if groups:
            for cls_name, methods in groups:
                buckets = min(workers, len(methods))
                if buckets <= 1:
                    tasks.append((0, f'{path.name}:{cls_name}', str(path), [f'{cls_name}.{m}' for m in methods]))
                    continue
                chunks: list[list[str]] = [[] for _ in range(buckets)]
                for idx, method in enumerate(methods):
                    chunks[idx % buckets].append(f'{cls_name}.{method}')
                for idx, chunk in enumerate(chunks, 1):
                    tasks.append((0, f'{path.name}:{cls_name}[{idx}/{buckets}]', str(path), chunk))
        else:
            priority = 0 if path.name in SPLIT_FILES else 1
            tasks.append((priority, path.name, str(path), None))
    tasks.sort(key=lambda item: (item[0], item[1]))
    return tasks


def _run_task(
    label: str,
    file_str: str,
    test_names: list[str] | None,
    extra_paths: list[str],
) -> tuple[str, int, int, int, int, float, bool, str]:
    started = monotonic()
    path = Path(file_str).resolve()
    parent = str(path.parent)
    for entry in reversed([parent, *extra_paths]):
        if entry and entry not in sys.path:
            sys.path.insert(0, entry)
    loader = unittest.TestLoader()
    mod_name = path.stem
    if test_names is None:
        suite = loader.loadTestsFromName(mod_name)
    else:
        suite = loader.loadTestsFromNames([f'{mod_name}.{name}' for name in test_names])
    buf = StringIO()
    result = unittest.TextTestRunner(stream=buf, verbosity=1).run(suite)
    elapsed = monotonic() - started
    ok = result.wasSuccessful() and result.testsRun > 0
    return (
        label,
        result.testsRun,
        len(result.skipped),
        len(result.failures),
        len(result.errors) + len(result.unexpectedSuccesses),
        elapsed,
        ok,
        buf.getvalue() if not ok else '',
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run unittest modules in parallel across worker processes.')
    parser.add_argument('--dir', action='append', default=[], help='Directory to discover test files in.')
    parser.add_argument('--files', nargs='*', default=[], help='Explicit test files to run.')
    parser.add_argument('--pattern', default='test_*.py', help='Glob pattern for --dir discovery.')
    parser.add_argument('--pythonpath', default='', help='Colon-separated extra sys.path entries.')
    parser.add_argument('--workers', type=int, default=min(4, os.cpu_count() or 1), help='Worker process count.')
    parser.add_argument('--granularity', choices=('auto', 'module'), default='auto')
    args = parser.parse_args(argv)

    files: list[Path] = []
    seen: set[Path] = set()
    for folder in args.dir:
        base = Path(folder).resolve()
        for path in sorted(base.glob(args.pattern)):
            if path.is_file() and path not in seen:
                seen.add(path)
                files.append(path)
    for item in args.files:
        path = Path(item).resolve()
        if not path.is_file():
            print(f'missing test file: {item}', file=sys.stderr)
            return 2
        if path not in seen:
            seen.add(path)
            files.append(path)
    if not files:
        print('no test files selected', file=sys.stderr)
        return 2

    extra_paths = [str(Path(p).resolve()) for p in args.pythonpath.split(':') if p]
    for folder in args.dir:
        resolved = str(Path(folder).resolve())
        if resolved not in extra_paths:
            extra_paths.append(resolved)
    workers = max(1, args.workers)
    tasks = _plan_tasks(files, workers, args.granularity)

    started = monotonic()
    total_run = 0
    total_skipped = 0
    total_failures = 0
    total_errors = 0
    failed_outputs: list[tuple[str, str]] = []

    if workers == 1 or len(tasks) == 1:
        outcomes = [_run_task(label, file_str, names, extra_paths) for _, label, file_str, names in tasks]
    else:
        outcomes = []
        with ProcessPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
            futures = {
                pool.submit(_run_task, label, file_str, names, extra_paths): label
                for _, label, file_str, names in tasks
            }
            for future in as_completed(futures):
                outcomes.append(future.result())

    for label, run_count, skip_count, fail_count, err_count, elapsed, ok, output in sorted(outcomes):
        total_run += run_count
        total_skipped += skip_count
        total_failures += fail_count
        total_errors += err_count
        status = 'PASS' if ok else 'FAIL'
        skip_note = f', skipped={skip_count}' if skip_count else ''
        print(f'[{status} {elapsed:5.2f}s] {label} ({run_count} tests{skip_note})')
        if not ok:
            failed_outputs.append((label, output))

    wall = monotonic() - started
    for label, output in failed_outputs:
        print(f'\n=== FAILURE: {label} ===\n{output}', file=sys.stderr)

    suffix = f' (skipped={total_skipped})' if total_skipped else ''
    if failed_outputs or total_run == 0:
        print(
            f'FAILED: Ran {total_run} tests in {wall:.3f}s (workers={workers}, '
            f'failures={total_failures}, errors={total_errors}){suffix}',
            file=sys.stderr,
        )
        return 1
    print(f'OK: Ran {total_run} tests in {wall:.3f}s (workers={workers}){suffix}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
