#!/usr/bin/env python3
"""Component distributions and isolation accuracy within each applicable subset."""
from __future__ import annotations

import argparse
import collections
import json
import re
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / 'results'
ROOT = Path(__file__).resolve().parents[1]

SUBSETS = {
    'mutation': '2.1.1-c-cpp-mutation',
    'configure': '2.1.2-optimization',
    'history': '2.2-history-regression',
    'dualtrack': '2.2.1-dualtrack',
}
# each method is only reported on the subset it was evaluated on (section 4.3)
METHOD_SUBSET = {
    'DiWi': 'mutation', 'RecBi': 'mutation', 'ETEM': 'mutation', 'LLM4CBI': 'mutation',
    'ODFL': 'configure', 'MultiConf': 'configure', 'CompSCAN': 'configure',
    'LocSeq': 'configure',
    'BASIC': 'history', 'BASIC-5h': 'history',
    'DualTrack': 'dualtrack', 'DualTrack-5h': 'dualtrack',
}


def gcc_bucket(files):
    tags = set()
    for bf in files:
        low = bf.lower()
        if bf.startswith(('gcc/cp/', 'gcc/cp-', 'gcc/c/', 'gcc/c-',
                          'gcc/fortran/', 'gcc/rust/', 'gcc/d/', 'gcc/objc/')):
            tags.add('frontend')
        elif re.match(r'^gcc/config/', bf) or any(
                k in low for k in ('rtl', 'reload', 'sched', 'dwarf', 'emit',
                                   'combine', 'final.c', 'recog', 'genoutput')):
            tags.add('backend')
        elif any(k in low for k in ('tree-', 'gimple', 'ssa', 'cfgexpand',
                                    'fold-const', 'match.pd', 'range', 'vect', 'loop')):
            tags.add('middle')
        elif bf.startswith(('gcc/lto/', 'gcc/ipa/')):
            tags.add('middle')
        elif bf.startswith('gcc/analyzer/'):
            tags.add('other')
        elif bf.startswith('gcc/'):
            tags.add('middle')
        else:
            tags.add('other')
    for b in ('frontend', 'middle', 'backend', 'other'):
        if b in tags:
            return b
    return 'other'


def llvm_bucket(files):
    tags = set()
    for bf in files:
        if bf.startswith('clang/'):
            tags.add('frontend')
        elif bf.startswith(('llvm/lib/CodeGen/', 'llvm/lib/Target/')):
            tags.add('backend')
        elif bf.startswith(('llvm/lib/Transforms/', 'llvm/lib/Analysis/',
                            'llvm/lib/IR/', 'llvm/lib/')):
            tags.add('middle')
        elif bf.startswith('llvm/'):
            tags.add('middle')
        else:
            tags.add('other')
    for b in ('frontend', 'middle', 'backend', 'other'):
        if b in tags:
            return b
    return 'other'


def load_selection(subset):
    path = ROOT / 'dataset' / subset / 'selection.json'
    doc = json.loads(path.read_text())
    return doc['entries']


def components(entries):
    """instance_id -> bucket, using each subset's own buggy_files."""
    cache = {}
    out = {}
    for proj in ('gcc', 'llvm'):
        path = ROOT / 'dataset' / '1-semantic' / f'{proj}.jsonl'
        for line in path.open():
            row = json.loads(line)
            cache[row['instance_id']] = row.get('buggy_files') or []
    buckets = {}
    for e in entries:
        iid = e['instance_id']
        files = cache.get(iid) or []
        buckets[iid] = (gcc_bucket(files) if e['project'] == 'gcc'
                        else llvm_bucket(files))
    return buckets


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tests', default=str(HERE / 'tests.jsonl'))
    ap.add_argument('--output', default=str(HERE / 'rq3-components.json'))
    args = ap.parse_args()

    rows = collections.defaultdict(dict)
    for line in Path(args.tests).open():
        r = json.loads(line)
        rows[r['method']][r['test_key']] = r

    report = {'subsets': {}, 'methods': {}}
    for name, subset in SUBSETS.items():
        entries = load_selection(subset)
        buckets = components(entries)
        entry_by_instance = {e['instance_id']: e for e in entries}

        dist = collections.Counter()
        for iid in {e['instance_id'] for e in entries}:
            dist[buckets[iid]] += 1
        report['subsets'][name] = {'instances': dict(dist)}

        for method, rs in rows.items():
            if METHOD_SUBSET.get(method) != name:
                continue
            block = {}
            for bucket in ('frontend', 'middle', 'backend'):
                sub = [r for r in rs.values()
                       if buckets.get(r['instance_id']) == bucket]
                if not sub:
                    continue
                n = len(sub)
                ranked = [r for r in sub if r['mfr'] is not None]
                block[bucket] = {
                    'tests': n, 'ranked': len(ranked),
                    'top': {f'Top-{k}': sum(r['top'][f'Top-{k}'] for r in sub) / n
                            for k in (1, 5, 10, 20)},
                    'MFR': sum(r['mfr'] for r in ranked) / len(ranked) if ranked else None,
                    'MAR': sum(r['mar'] for r in ranked) / len(ranked) if ranked else None,
                }
            report['methods'].setdefault(method, {})[name] = block

    Path(args.output).write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n')
    for name in SUBSETS:
        d = report['subsets'][name]['instances']
        tot = sum(d.values())
        print(f'{name:12s} instances={tot:5d} ' +
              ' '.join(f'{k}={v}({100*v/tot:.1f}%)' for k, v in
                       sorted(d.items(), key=lambda x: -x[1])))


if __name__ == '__main__':
    main()
