#!/usr/bin/env python3
"""Secondary statistics quoted in section 5.2 (oracle split, ties, head-to-head)."""
import collections
import glob
import itertools
import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / 'results'
ROOT = Path(__file__).resolve().parents[1]

rows = collections.defaultdict(dict)
for line in (HERE / 'tests.jsonl').open():
    r = json.loads(line)
    rows[r['method']][r['test_key']] = r

out = {}


def block(subset):
    n = len(subset)
    rk = [r for r in subset if r['mfr'] is not None]
    return {
        'tests': n,
        'ranked': len(rk),
        'all_tie': sum(1 for r in subset if r['all_tie']),
        'mfr': sum(r['mfr'] for r in rk) / len(rk) if rk else None,
        'top': {k: sum(r['top'][k] for r in subset) / n if n else None
                for k in ('Top-1', 'Top-5', 'Top-10', 'Top-20')},
    }


# 1. oracle kind x method
out['by_kind'] = {}
for method in ('DiWi', 'RecBi', 'ETEM', 'LLM4CBI', 'MultiConf', 'CompSCAN', 'ODFL', 'LocSeq'):
    if method not in rows:
        continue
    out['by_kind'][method] = {}
    for kind in ('diff', 'ordinary'):
        out['by_kind'][method][kind] = block([r for r in rows[method].values() if r['kind'] == kind])
    out['by_kind'][method]['llvm_ordinary'] = block(
        [r for r in rows[method].values() if r['kind'] == 'ordinary' and r['project'] == 'llvm'])

# 2. within-instance control: LLVM instances that contain both kinds
pairs = collections.defaultdict(lambda: collections.defaultdict(list))
for key, r in rows['ETEM'].items():
    if r['project'] == 'llvm':
        pairs[r['instance_id']][r['kind']].append(key)
both = {i: d for i, d in pairs.items() if len(d) == 2}
out['within_instance'] = {'instances': len(both)}
for method in ('DiWi', 'RecBi', 'ETEM', 'LLM4CBI'):
    entry = {}
    for kind in ('ordinary', 'diff'):
        keys = [k for i in both for k in both[i][kind]]
        entry[kind] = block([rows[method][k] for k in keys if k in rows[method]])
    out['within_instance'][method] = entry

# 3. head-to-head on commonly ranked tests
def head_to_head(a, b, scope='all'):
    A = {k: v for k, v in rows[a].items() if scope == 'all' or v['project'] == scope}
    B = {k: v for k, v in rows[b].items() if scope == 'all' or v['project'] == scope}
    common = [k for k in A if k in B]
    bothr = [k for k in common if A[k]['mfr'] is not None and B[k]['mfr'] is not None]
    return {
        'common': len(common),
        'both_ranked': len(bothr),
        'a_better': sum(1 for k in bothr if A[k]['mfr'] < B[k]['mfr']),
        'b_better': sum(1 for k in bothr if A[k]['mfr'] > B[k]['mfr']),
        'top20_both': sum(1 for k in common if A[k]['top']['Top-20'] and B[k]['top']['Top-20']),
        'top20_a_only': sum(1 for k in common if A[k]['top']['Top-20'] and not B[k]['top']['Top-20']),
        'top20_b_only': sum(1 for k in common if B[k]['top']['Top-20'] and not A[k]['top']['Top-20']),
    }


out['head_to_head'] = {
    'MultiConf-CompSCAN': {s: head_to_head('MultiConf', 'CompSCAN', s) for s in ('gcc', 'llvm', 'all')},
    'ETEM-LLM4CBI': {s: head_to_head('ETEM', 'LLM4CBI', s) for s in ('gcc', 'llvm', 'all')},
    'BASIC-DualTrack': {'all': head_to_head('BASIC', 'DualTrack')},
}

# 9. paired comparison restricted to non-degenerate rankings on both sides
def paired(a, b, scope):
    A = {k: v for k, v in rows[a].items() if scope == 'all' or v['project'] == scope}
    B = {k: v for k, v in rows[b].items() if scope == 'all' or v['project'] == scope}
    ks = [k for k in A if k in B and A[k]['mfr'] is not None and B[k]['mfr'] is not None
          and not A[k]['all_tie'] and not B[k]['all_tie']]
    if not ks:
        return None
    return {'n': len(ks),
            'mfr_a': sum(A[k]['mfr'] for k in ks) / len(ks),
            'mfr_b': sum(B[k]['mfr'] for k in ks) / len(ks),
            'a_better': sum(1 for k in ks if A[k]['mfr'] < B[k]['mfr']),
            'b_better': sum(1 for k in ks if B[k]['mfr'] < A[k]['mfr'])}


out['paired_nondegenerate'] = {}
for a, b in itertools.combinations(['DiWi', 'RecBi', 'ETEM', 'LLM4CBI'], 2):
    out['paired_nondegenerate'][f'{a}-{b}'] = {s: paired(a, b, s) for s in ('gcc', 'all')}

# 10. Top-N restricted to non-degenerate rankings
out['nondegenerate_top'] = {}
for method in ('DiWi', 'RecBi', 'ETEM', 'LLM4CBI'):
    sub = [r for r in rows[method].values() if r['mfr'] is not None and not r['all_tie']]
    out['nondegenerate_top'][method] = block(sub)

# 11. history methods restricted to the DualTrack universe
dual = set(rows['DualTrack'])
out['history_on_dualtrack'] = {m: block([v for k, v in rows[m].items() if k in dual])
                               for m in ('BASIC', 'BASIC-5h', 'DualTrack', 'DualTrack-5h')}

for method, data in out['within_instance'].items():
    if method == 'instances':
        continue
    comparisons = []
    for kinds in both.values():
        first_ranks = [[rows[method][k]['mfr'] for k in kinds[kind]
                        if rows[method][k]['mfr'] is not None] for kind in ('ordinary', 'diff')]
        if all(first_ranks):
            ordinary, diff = map(statistics.mean, first_ranks)
            comparisons.append(diff < ordinary)
    data['paired_instances'] = len(comparisons)
    data['differential_better'] = sum(comparisons)

import gzip
def candidates(method):
    sets = {}
    for shard in (ROOT / 'experiment_results').glob(f'*/{method}/round-1.jsonl.gz'):
        with gzip.open(shard, 'rt') as stream:
            for row in map(json.loads, stream):
                sets[row['test_id']] = {p for p, score in row['ranking']}
    return sets

multi, scan = candidates('MultiConf'), candidates('CompSCAN')
common = multi.keys() & scan.keys()
out['configuration_candidates'] = {
    'paired_tests': len(common),
    'compscan_subset': sum(scan[k] <= multi[k] for k in common),
    'median_jaccard': statistics.median(len(scan[k] & multi[k]) / len(scan[k] | multi[k]) for k in common),
    'median_files': {m: statistics.median(map(len, sets.values())) for m, sets in
                     [('MultiConf', multi), ('CompSCAN', scan)]}}
(HERE / 'analysis-extra.json').write_text(json.dumps(out, indent=1, ensure_ascii=False) + '\n')
print('paired', json.dumps(out['paired_nondegenerate'], ensure_ascii=False)[:400])
