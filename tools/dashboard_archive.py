"""Build a separate read-only HG1 dashboard snapshot from a verified, archived review."""
import argparse
from hashlib import sha256
from pathlib import Path

from prism_core.review_facts import manifest_review
from prism_runtime.dashboard_documents import publish_documents
from prism_runtime.documents import load_json, read_file
from prism_runtime.progress import _atomic_write_json, write_progress_atomic


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('progress', 'gate', 'bundle', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--review-sha256', required=True, help='Independently verified SHA-256 of HG1_REVIEW.md')
    args = parser.parse_args()
    progress = load_json(args.progress)
    gate = load_json(args.gate)
    manifest = load_json(args.bundle / 'hg1_manifest.json')
    raw = read_file(args.bundle / 'HG1_REVIEW.md')
    text = raw.decode('utf-8')
    if (progress.get('schema') != 'prism.chip-progress/v1'
            or any(progress.get(k) != manifest[k] for k in ('project', 'epoch', 'commit_sha'))
            or any(gate[k] != manifest[k] for k in ('project', 'epoch', 'overall_status', 'freeze_allowed'))
            or any(manifest[k] != value for k, value in manifest_review(gate).items())
            or sha256(raw).hexdigest() != args.review_sha256
            or not text or progress['dossiers']['hg1'] != text[:48000]):
        parser.error('archive identity, review digest, ballot or preview mismatch')
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    target = args.output / 'progress.json'
    for key in ('signing', 'dossiers', 'dossier_index'):
        progress.pop(key, None)
    publish_documents(target, progress, {'hg1': text}, manifest, gate, _atomic_write_json)
    write_progress_atomic(target, progress)
    print(target)


if __name__ == '__main__':
    main()
