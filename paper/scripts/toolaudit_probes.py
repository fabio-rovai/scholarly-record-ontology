#!/usr/bin/env python3
"""Build the frozen probe set for the tool audit (paper/toolaudit/preregistration.yaml).

Strata come from the cached register sets of both snapshots (data/raw/audit_sets.pkl, built by audit_prior.py):
  C_xxxx  works by which of RW, CR, EP, OA assert them retracted in December (15 patterns; e.g. C_RW_CR_EP_OA)
  NOTICE_FIXED   notice DOIs OpenAlex flagged in August and not in December (the 2026-11-15 fix)
  NOTICE_OTHER   other notice DOIs no register asserts retracted
  EOC_ONLY       expression of concern only (RW or Crossref), not retracted, not a notice
  CORR_ONLY      correction only (RW), not retracted, not a notice
  REINSTATED     reinstated in RW, not retracted
  NEW            retracted in December by RW, CR or EP, flagged by no register in August (latency)
  CONTROL        random Crossref journal articles in no register set
Seeded sampling; the output is frozen and hashed in the preregistration before any tool is queried.

  python3 -I paper/scripts/toolaudit_probes.py      -> paper/toolaudit/probes.tsv
"""
import itertools, json, os, pickle, random, sys, time, urllib.request, urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'paper', 'toolaudit')
SEED = 20261221
PER_CELL, PER_EXTRA, N_CONTROL = 100, 150, 200
UA = 'sro-census/0.1'
REG = ['RW', 'CR', 'EP', 'OA']

S = pickle.load(open(os.path.join(ROOT, 'data', 'raw', 'audit_sets.pkl'), 'rb'))
A, D = S['aug'], S['dec']
rng = random.Random(SEED)


def notice(X):
    return X['RW_NOTICE'] | X['EP_NOTICE'] | X['CR_NOTICE']


def retracted(X):  # asserted retracted by a register other than OpenAlex (audit_prior.classify)
    return X['RW'] | X['CR'] | X['EP']


def sample(pool, k):
    pool = sorted(pool)
    return pool if len(pool) <= k else rng.sample(pool, k)


rows, used = [], set()


def add(dois, stratum):
    for d in dois:
        if d in used:
            continue
        used.add(d)
        rows.append((d, stratum))


notice_only_dec = notice(D) - retracted(D)
union = (D['RW'] | D['CR'] | D['EP'] | D['OA']) - notice_only_dec
for k in range(4, 0, -1):
    for combo in itertools.combinations(REG, k):
        cell = set.intersection(*(D[r] for r in combo)) & union
        for r in REG:
            if r not in combo:
                cell -= D[r]
        add(sample(cell, PER_CELL), 'C_' + '_'.join(combo))
add(sample((notice_only_dec & A['OA']) - D['OA'], PER_EXTRA), 'NOTICE_FIXED')
add(sample(notice_only_dec - A['OA'] - D['OA'], PER_CELL), 'NOTICE_OTHER')
bad = retracted(D) | notice(D) | D['OA']
add(sample((D['RW_EOC'] | D['CR_EOC']) - bad, PER_CELL), 'EOC_ONLY')
add(sample(D['RW_CORR'] - bad - D['RW_EOC'] - D['CR_EOC'], PER_CELL), 'CORR_ONLY')
add(sample(D['RW_REINST'] - bad, PER_CELL), 'REINSTATED')
everything_aug = retracted(A) | A['OA'] | notice(A)
add(sample(retracted(D) - everything_aug - notice(D), PER_EXTRA), 'NEW')

# controls: random Crossref journal articles in no register set at either snapshot
known = set()
for X in (A, D):
    for v in X.values():
        known |= v
ctrl = []
while len(ctrl) < N_CONTROL:
    u = 'https://api.crossref.org/works?' + urllib.parse.urlencode(
        {'sample': 100, 'filter': 'type:journal-article,from-pub-date:2000-01-01', 'select': 'DOI'})
    req = urllib.request.Request(u, headers={'User-Agent': UA})
    items = json.loads(urllib.request.urlopen(req, timeout=60).read())['message']['items']
    for it in items:
        d = it['DOI'].lower()
        if d not in known and d not in ctrl:
            ctrl.append(d)
    time.sleep(1)
add(ctrl[:N_CONTROL], 'CONTROL')

os.makedirs(OUT, exist_ok=True)
with open(os.path.join(OUT, 'probes.tsv'), 'w') as fh:
    fh.write('pid\tdoi\tstratum\t' + '\t'.join(f'{s}_{r}' for s in ('aug', 'dec') for r in REG)
             + '\taug_notice\tdec_notice\n')
    for i, (d, st) in enumerate(rows, 1):
        flags = [str(int(d in X[r])) for X in (A, D) for r in REG]
        fh.write(f'P{i:04d}\t{d}\t{st}\t' + '\t'.join(flags)
                 + f'\t{int(d in notice(A))}\t{int(d in notice(D))}\n')
from collections import Counter
print(len(rows), Counter(st for _, st in rows))
