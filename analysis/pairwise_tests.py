#!/usr/bin/env python3
"""Pairwise Mann-Whitney U tests on per-test MFR, within method families.

Families (as agreed for the paper):
  mutation  : DiWi, RecBi, ETEM, LLM4CBI        (Mutation subset)
  configure : ODFL, MultiConf, CompSCAN[, LocSeq] (Configure subset; LocSeq is LLVM-only)
  history   : BASIC, DualTrack                  (on the DualTrack subset)

Comparison uses each pair's common applicable tests. Tests whose faulty file never
appears in a method's ranking stay in that method's Top-N denominator but cannot be
given a rank, so they are excluded from the MFR test and counted separately.
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAMILIES = {
    'mutation': ['DiWi', 'RecBi', 'ETEM', 'LLM4CBI'],
    'configure': ['ODFL', 'MultiConf', 'CompSCAN', 'LocSeq'],
    'history': ['BASIC', 'DualTrack'],
}
SCOPES = ('gcc', 'llvm', 'all')


def load(path):
    rows = {}
    for line in Path(path).open():
        if not line.strip():
            continue
        row = json.loads(line)
        rows.setdefault(row['method'], []).append(row)
    return rows


def mann_whitney(a, b):
    """Two-sided rank-sum p value with tie correction, normal approximation.

    Returns (U, p) where U is the smaller of the two U statistics.
    """
    n1, n2 = len(a), len(b)
    if n1 == 0 or n2 == 0:
        return None, None
    pooled = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks = [0.0] * len(pooled)
    ties = []
    i = 0
    while i < len(pooled):
        j = i
        while j + 1 < len(pooled) and pooled[j + 1][0] == pooled[i][0]:
            j += 1
        avg = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[k] = avg
        ties.append(j - i + 1)
        i = j + 1
    r1 = sum(ranks[k] for k, (_, g) in enumerate(pooled) if g == 0)
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    mu = n1 * n2 / 2.0
    n = n1 + n2
    tie_term = sum(t ** 3 - t for t in ties) / (n * (n - 1)) if n > 1 else 0.0
    sigma2 = n1 * n2 / 12.0 * ((n + 1) - tie_term)
    if sigma2 <= 0:
        return min(u1, u2), 1.0
    z = (min(u1, u2) - mu + 0.5) / (sigma2 ** 0.5)
    p = _erfc(abs(z) / (2 ** 0.5))
    return min(u1, u2), min(p, 1.0)


def _erfc(x):
    import math
    return math.erfc(x)


def pairwise(rows, family, scope):
    methods = [m for m in FAMILIES[family] if m in rows]
    out = []
    for a, b in itertools.combinations(methods, 2):
        A = {r['test_key']: r for r in rows[a]
             if r['mfr'] is not None and (scope == 'all' or r['project'] == scope)}
        B = {r['test_key']: r for r in rows[b]
             if r['mfr'] is not None and (scope == 'all' or r['project'] == scope)}
        common = sorted(set(A) & set(B))
        if not common:
            out.append({'a': a, 'b': b, 'scope': scope, 'n': 0})
            continue
        xa = [A[k]['mfr'] for k in common]
        xb = [B[k]['mfr'] for k in common]
        u, p = mann_whitney(xa, xb)
        out.append({'a': a, 'b': b, 'scope': scope, 'n': len(common),
                    'median_a': sorted(xa)[len(xa) // 2],
                    'median_b': sorted(xb)[len(xb) // 2],
                    'U': u, 'p': p})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tests', help='per-test JSONL from paper_metrics.py --dump-tests')
    parser.add_argument('--output', required=True)
    parser.add_argument('--domain', default='all', choices=('all', 'gcc', 'llvm'),
                        help='restrict the comparison to one compiler')
    args = parser.parse_args()

    rows = load(args.tests)
    report = {}
    for family in FAMILIES:
        family_rows = {}
        for method in FAMILIES[family]:
            if method not in rows:
                continue
            subset = list(rows[method])
            if family == 'history' and method == 'BASIC':
                # compare on the DualTrack subset (both must be applicable)
                twin = {r['test_key'] for r in rows.get('DualTrack', [])
                        if args.domain == 'all' or r['project'] == args.domain}
                subset = [r for r in subset if r['test_key'] in twin]
            family_rows[method] = subset
        report[family] = pairwise(family_rows, family, args.domain)

    Path(args.output).write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n')
    for family, results in report.items():
        print(f'== {family}')
        for r in results:
            if not r.get('n'):
                print(f"   {r['a']:9s} vs {r['b']:9s}  (no common tests)")
                continue
            sig = '**' if r['p'] < 0.01 else ('*' if r['p'] < 0.05 else '  ')
            print(f"   {r['a']:9s} vs {r['b']:9s} n={r['n']:5d} "
                  f"med={r['median_a']:7.1f}/{r['median_b']:7.1f} p={r['p']:.3g} {sig}")


if __name__ == '__main__':
    main()
