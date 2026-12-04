"""Compute fix component, oracle and test language distributions."""
import json, re, sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results'

SKIP = re.compile(r'(ChangeLog|ReleaseNotes|NEWS|CHANGES|\.md$|\.rst$|\.txt$|\.cfg$|'
                  r'Makefile|CMakeLists|\.cmake$|\.py$|configure|test/|testsuite/|unittests/)')

LANG = {'c':'C','h':'C/C++ Header','cc':'C++','cpp':'C++','C':'C++','cxx':'C++',
        'cppm':'C++ Module','f90':'Fortran','f95':'Fortran','f03':'Fortran','f08':'Fortran',
        'f':'Fortran','F90':'Fortran','F':'Fortran','m2':'Modula-2','mod':'Modula-2',
        'll':'LLVM IR','hlsl':'HLSL','mlir':'MLIR','s':'Assembly','S':'Assembly','mir':'MIR',
        'm':'Objective-C','mm':'Objective-C++','cl':'OpenCL','hip':'HIP','cu':'CUDA'}

def gcc_component(path):
    p = path.split('/')
    if p[0] == 'gcc' and len(p) >= 3:
        return None if p[1] == 'doc' else f'gcc/{p[1]}'
    if p[0] == 'gcc' and len(p) == 2:
        f = p[1]
        chains = [
            (lambda: f.startswith(('tree-','generic-')) or f == 'match.pd', 'gcc/tree-optimization'),
            (lambda: f.startswith('gimple') and not f.startswith('gimplify'), 'gcc/gimple'),
            (lambda: f.startswith('gimplify'), 'gcc/gimplify'),
            (lambda: f.startswith('ipa-'), 'gcc/ipa'),
            (lambda: f.startswith(('rtl','ree','reload')), 'gcc/rtl'),
            (lambda: f.startswith(('lra','reload')), 'gcc/register-alloc'),
            (lambda: f.startswith(('dwarf','debug','btf')), 'gcc/debug'),
            (lambda: f.startswith(('fold-','wide-int')), 'gcc/fold'),
            (lambda: f.startswith(('range','value-range')), 'gcc/ranger'),
            (lambda: f.startswith(('optabs','emit-rtl','expmed','expr','cfgexpand')), 'gcc/expand'),
            (lambda: f.startswith(('combine','simplify-rtx')), 'gcc/combine'),
            (lambda: f.startswith(('stor-layout','varasm')), 'gcc/codegen'),
        ]
        for cond, name in chains:
            if cond():
                return name
        return 'gcc/core'
    if p[0].startswith('lib'):
        return p[0]
    return '/'.join(p[:2]) if len(p) >= 2 else p[0]

def llvm_component(path):
    p = path.split('/')
    if len(p) >= 2 and p[1] == 'docs':
        return None
    if len(p) >= 3 and p[1] == 'lib':
        return f'{p[0]}/{p[2]}'
    if len(p) >= 4 and p[1] == 'include' and p[2] == p[0]:
        return f'{p[0]}/{p[3]}'
    if len(p) >= 3 and p[1] == 'include':
        return f'{p[0]}/{p[2]}'
    return '/'.join(p[:2]) if len(p) >= 2 else p[0]

def components(rows, fn):
    c = Counter()
    for r in rows:
        comp = None
        for bf in r.get('buggy_files', []):
            if not SKIP.search(bf):
                comp = fn(bf)
                if comp:
                    break
        if not comp and r.get('buggy_files'):
            comp = fn(r['buggy_files'][0])
        c[comp or 'unknown'] += 1
    return c

def gcc_oracle(t):
    if not t: return 'Undetected'
    if re.search(r'dg-do\s+run|dg-lto-do\s+run|c-torture/execute/', t): return 'Execution'
    if re.search(r'dg-error|dg-warning|dg-bogus|dg-note|dg-message|dg-ice', t): return 'Diagnostic'
    if re.search(r'scan-tree-dump|scan-rtl-dump|scan-ipa-dump', t): return 'IR scan'
    if re.search(r'scan-assembler', t): return 'Other'
    if re.search(r'dg-do\s+compile|dg-lto-do\s+compile|dg-do\s+assemble', t): return 'Compile'
    if re.search(r'dg-do\s+link|dg-lto-do\s+link', t): return 'Other'
    return 'Undetected'

def llvm_oracle(t):
    if not t: return 'Undetected'
    if re.search(r'expected-error|expected-warning|expected-note', t): return 'Diagnostic'
    if re.search(r'FileCheck', t): return 'FileCheck'
    if re.search(r';\s*\w+(-NEXT|-NOT|-SAME|-DAG|-LABEL|-COUNT-\d+)\s*:', t): return 'FileCheck'
    if re.search(r';\s*CHECK\s*:', t): return 'FileCheck'
    if re.search(r'RUN:.*\bnot\b', t): return 'Expect-fail'
    if re.search(r'-fsyntax-only|-emit-obj', t): return 'Compile'
    return 'Undetected'

def languages(rows):
    c = Counter()
    for r in rows:
        files = r.get('test_cases') or r.get('diff_test_cases') or []
        if not files:
            c['Unknown'] += 1; continue
        ext = files[0].rsplit('.', 1)[-1] if '.' in files[0] else 'unknown'
        c[LANG.get(ext, 'Other')] += 1
    return c

def pack(counter, total, top_n=10):
    items = counter.most_common()
    top, rest = items[:top_n], sum(v for _, v in items[top_n:])
    return {'top': [[n, v, round(v / total * 100, 1)] for n, v in top],
            'other_count': rest, 'other_pct': round(rest / total * 100, 1),
            'other_n': max(len(items) - top_n, 0), 'unique': len(items), 'total': total}

data = {p: [json.loads(l) for l in open(ROOT / f'dataset/1-semantic/{p}.jsonl') if l.strip()]
        for p in ('gcc', 'llvm')}
res = {'counts': {}, 'instances': {}, 'tests': {}, 'components': {}, 'oracles': {}, 'languages': {}}

for p, fn, det in (('gcc', gcc_component, gcc_oracle), ('llvm', llvm_component, llvm_oracle)):
    rows = data[p]
    res['instances'][p] = len(rows)
    res['tests'][p] = {'ordinary': sum(len(r.get('test_cases') or []) for r in rows),
                       'diff': sum(len(r.get('diff_test_cases') or []) for r in rows),
                       'instances_with_diff_patch': sum(1 for r in rows if r.get('diff_test_patch')),
                       'instances_with_diff_cases': sum(1 for r in rows if r.get('diff_test_cases'))}
    oc = Counter(det(r.get('test_patch', '')) for r in rows)
    res['oracles'][p] = {k: [v, round(v / len(rows) * 100, 1)] for k, v in oc.most_common()}
    res['components'][p] = pack(components(rows, fn), len(rows))
    totals = languages(rows)
    names = ('C', 'C++', 'Fortran', 'Modula-2') if p == 'gcc' else ('LLVM IR', 'C++', 'C', 'MLIR', 'HLSL', 'Fortran')
    visible = {name: totals[name] for name in names}
    visible['Other'] = len(rows) - sum(visible.values())
    res['languages'][p] = {k: [v, round(100*v/len(rows), 1)] for k, v in visible.items()}

res['counts'] = {'instances_total': sum(res['instances'].values()),
                 'tests_total': sum(v['ordinary'] + v['diff'] for v in res['tests'].values()),
                 'scaleup_vs_195': round(sum(res['instances'].values()) / 195, 2)}

semantic = ROOT / 'dataset' / '1-semantic'
with (semantic / 'spot-check.jsonl').open() as stream:
    comparable = [r for r in map(json.loads, stream) if r['comparable']]
res['audit'] = {'manually_checked_instances': len(json.loads((semantic / 'manual-checks.json').read_text())),
                'comparable_tests': len(comparable),
                'disagreements': sum(r['review'] != r['spot_review'] for r in comparable)}
OUT.mkdir(exist_ok=True)
(OUT / 'dataset_stats_5201.json').write_text(json.dumps(res, indent=1, ensure_ascii=False))
print(json.dumps(res, indent=1, ensure_ascii=False))
