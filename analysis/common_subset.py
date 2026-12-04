#!/usr/bin/env python3
"""Mutation x Configure overlap: how large it is, and what the two families do on it.

Finding 4 compares the configuration family against the mutation family.  The two
subsets are not disjoint, so the same tests can be scored for both families; this
script reports that controlled comparison next to each family's own-subset numbers.
"""
from __future__ import annotations

import collections
import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / 'results'
ROOT = Path(__file__).resolve().parents[1]

SUBSETS = {
    'mutation': '2.1.1-c-cpp-mutation',
    'configure': '2.1.2-optimization',
}
METHODS = ('DiWi', 'RecBi', 'ETEM', 'LLM4CBI', 'ODFL', 'MultiConf', 'CompSCAN')


def selection(name):
    doc = json.loads((ROOT / 'dataset' / SUBSETS[name] / 'selection.json').read_text())
    return doc['entries']


def mann_whitney(a, b):
    """Two-sided tie-corrected Mann-Whitney U, normal approximation."""
    import math
    n1, n2 = len(a), len(b)
    pooled = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks = [0.0] * len(pooled)
    i = 0
    while i < len(pooled):
        j = i
        while j + 1 < len(pooled) and pooled[j + 1][0] == pooled[i][0]:
            j += 1
        mid = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[k] = mid
        i = j + 1
    r1 = sum(r for r, (_, g) in zip(ranks, pooled) if g == 0)
    u1 = r1 - n1 * (n1 + 1) / 2
    mu = n1 * n2 / 2
    # tie correction
    counts = collections.Counter(v for v, _ in pooled)
    tie = sum(t ** 3 - t for t in counts.values())
    n = n1 + n2
    sigma = math.sqrt(n1 * n2 / 12 * ((n + 1) - tie / (n * (n - 1))))
    if sigma == 0:
        return u1, 1.0
    z = (u1 - mu) / sigma
    p = math.erfc(abs(z) / math.sqrt(2))
    return u1, p


def main():
    mut = selection('mutation')
    cfg = selection('configure')
    mut_keys = {e['selection_id'] for e in mut}
    cfg_keys = {e['selection_id'] for e in cfg}
    common = mut_keys & cfg_keys
    mut_inst = {e['instance_id'] for e in mut}
    cfg_inst = {e['instance_id'] for e in cfg}

    rows = collections.defaultdict(dict)
    for line in (HERE / 'tests.jsonl').open():
        r = json.loads(line)
        if r['test_key'] in common:
            rows[r['method']][r['test_key']] = r

    per_method = {}
    for m in METHODS:
        rs = list(rows.get(m, {}).values())
        n = len(rs)
        ranked = [r for r in rs if r['mfr'] is not None]
        per_method[m] = {
            'tests': n,
            'ranked': len(ranked),
            'Top-1': sum(r['top']['Top-1'] for r in rs),
            'Top-5': sum(r['top']['Top-5'] for r in rs),
            'Top-10': sum(r['top']['Top-10'] for r in rs),
            'Top-20': sum(r['top']['Top-20'] for r in rs),
            'MFR': (sum(r['mfr'] for r in ranked) / len(ranked)) if ranked else None,
            'MAR': (sum(r['mar'] for r in ranked) / len(ranked)) if ranked else None,
        }

    pairs = {}
    for a, b in (('CompSCAN', 'LLM4CBI'), ('MultiConf', 'LLM4CBI'),
                 ('MultiConf', 'ETEM'), ('MultiConf', 'DiWi')):
        ka = {k: v['mfr'] for k, v in rows[a].items() if v['mfr'] is not None}
        kb = {k: v['mfr'] for k, v in rows[b].items() if v['mfr'] is not None}
        keys = sorted(set(ka) & set(kb))
        A = [ka[k] for k in keys]
        B = [kb[k] for k in keys]
        u, p = mann_whitney(A, B)
        pairs[f'{a} vs {b}'] = {
            'n': len(keys), 'median_a': statistics.median(A),
            'median_b': statistics.median(B),
            'mean_a': sum(A) / len(A), 'mean_b': sum(B) / len(B),
            'U': u, 'p': p,
        }

    out = {
        'instances': {'mutation': len(mut_inst), 'configure': len(cfg_inst),
                      'intersection': len(mut_inst & cfg_inst)},
        'tests': {'mutation': len(mut_keys), 'configure': len(cfg_keys),
                  'intersection': len(common)},
        'per_method': per_method,
        'pairs': pairs,
    }
    (HERE / 'common-subset.json').write_text(
        json.dumps(out, indent=1, ensure_ascii=False) + '\n')
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == '__main__':
    main()
