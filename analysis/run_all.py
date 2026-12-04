"""Reproduce the study tables from public file rankings and dataset selections."""
import collections
import gzip
import itertools
import json
import statistics
import subprocess
import sys
import tempfile
import sqlite3
from decimal import Decimal
from pathlib import Path

from rq3_components import METHOD_SUBSET, SUBSETS

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results'
CUTS = (1, 5, 10, 20)


def selection(layer):
    return json.loads((ROOT / 'dataset' / layer / 'selection.json').read_text())['entries']


def write(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2) + '\n')


def observe(entry, rounds, truth):
    scores = collections.defaultdict(list)
    for line in rounds:
        for path, score in json.loads(line)['ranking']:
            scores[path].append(Decimal(score))
    means = {p: sum(v) / len(v) for p, v in scores.items()}
    groups = collections.Counter(means.values())
    position = 1
    midpoints = {}
    for score, size in sorted(groups.items(), reverse=True):
        midpoints[score] = position + (size - 1) / 2
        position += size
    hits = [midpoints[means[p]] for p in truth if p in means]
    return dict(test_key=entry['test_id'], instance_id=entry['instance_id'],
                project=entry['project'], kind=entry['kind'], all_tie=len(groups) == 1,
                candidates=len(means), distinct_scores=len(groups),
                mfr=min(hits) if hits else None, mar=statistics.mean(hits) if hits else None,
                top={f'Top-{k}': int(bool(hits) and min(hits) <= k) for k in CUTS})


def observations(method, subset, project):
    entries = [e for e in selection(SUBSETS[subset]) if e['project'] == project]
    with (ROOT / 'dataset' / SUBSETS[subset] / f'{project}.jsonl').open() as stream:
        truth = {r['instance_id']: set(r['buggy_files']) for r in map(json.loads, stream)}
    with tempfile.TemporaryDirectory() as tmp, sqlite3.connect(Path(tmp) / 'ranks') as db:
        db.execute('create table ranks (test text, round integer, line text, primary key(test,round))')
        shards = ROOT / 'experiment_results' / project / method
        for n in range(1, 6 if subset == 'mutation' else 2):
            with gzip.open(shards / f'round-{n}.jsonl.gz','rt') as stream:
                db.executemany('insert into ranks values (?,?,?)',
                               ((json.loads(line)['test_id'], n, line) for line in stream))
        known = {e['test_id'] for e in entries}
        if any(k not in known for k, in db.execute('select distinct test from ranks')):
            raise ValueError(f'Unknown test in {method}/{project}')
        for e in entries:
            lines = (line for line, in db.execute('select line from ranks where test=? order by round',(e['test_id'],)))
            yield observe(e, lines, truth[e['instance_id']])


def block(rows):
    ranked = [r for r in rows if r['mfr'] is not None]
    return dict(tests=len(rows), misses=len(rows)-len(ranked),
                hits={f'Top-{k}':sum(r['top'][f'Top-{k}'] for r in rows) for k in CUTS},
                MFR=statistics.mean(r['mfr'] for r in ranked) if ranked else None,
                MAR=statistics.mean(r['mar'] for r in ranked) if ranked else None,
                all_tie=sum(r['all_tie'] for r in rows),
                median_candidates=statistics.median(r['candidates'] for r in rows if r['candidates']))


def main():
    OUT.mkdir(exist_ok=True)
    sets = {name:{e['instance_id'] for e in selection(layer)} for name,layer in SUBSETS.items()}
    counts = {name:dict(instances=len(sets[name]),tests=len(selection(layer))) for name,layer in SUBSETS.items()}
    universe = selection('1-semantic')
    counts['released'] = dict(instances=len({e['instance_id'] for e in universe}),tests=len(universe))
    regions = collections.Counter(tuple(name for name in ('mutation','configure','history') if e in sets[name])
                                  for e in {r['instance_id'] for r in universe})
    counts['overlap_instances'] = {' & '.join(key) or 'outside':n for key,n in regions.items()}
    write('subsets.json', counts)
    from overlap import draw
    draw(regions, OUT / 'subset-overlap.svg')
    metrics = {}
    hits = {k:set() for k in CUTS}
    with (OUT / 'tests.jsonl').open('w') as stream:
        for method, subset in METHOD_SUBSET.items():
            pooled = []
            metrics[method] = {}
            for project in (('llvm',) if method == 'LocSeq' else ('gcc','llvm')):
                rows = list(observations(method, subset, project))
                metrics[method][project] = block(rows)
                pooled.extend(rows)
                for r in rows:
                    for k in CUTS:
                        if r['top'][f'Top-{k}']:hits[k].add(r['test_key'])
                    stream.write(json.dumps(dict(method=method,**r))+'\n')
            metrics[method]['all'] = block(pooled)
    write('accuracy.json',metrics)
    write('common-denominator.json',dict(denominator=len(universe),methods={m:v['all']['hits'] for m,v in metrics.items()},
                                         union={f'Top-{k}':len(v) for k,v in hits.items()}))
    def run(name,*args):
        subprocess.run([sys.executable,str(Path(__file__).with_name(name+'.py')),*args],check=True)
    for name in ('dataset_stats','rq3_components','common_subset','analysis_extra'):
        run(name)
    for domain in ('all','gcc','llvm'):
        run('pairwise_tests',str(OUT/'tests.jsonl'),'--domain',domain,'--output',str(OUT/f'pairwise-{domain}.json'))


if __name__ == '__main__':
    main()
