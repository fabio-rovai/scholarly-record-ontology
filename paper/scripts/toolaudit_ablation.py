#!/usr/bin/env python3
"""Title-marker ablation, a follow-up to the tool audit (paper/toolaudit/ablation_preregistration.yaml).

  python3 -I paper/scripts/toolaudit_ablation.py build              # write paper/toolaudit/ablation_probes.tsv
  python3 -I paper/scripts/toolaudit_ablation.py run <model>        # qwen_local gemma_local gemini gemini_search
  python3 -I paper/scripts/toolaudit_ablation.py analyse            # paper/toolaudit/ablation_results.json

The prompt, models, temperature and parsing rule are those of the registered audit (commit 92795e8); only the
title, journal and year fields change. Baseline answers are the registered audit's runs (paper/toolaudit/runs/).
"""
import json, os, random, re, sys, time, urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
TA = os.path.join(ROOT, 'paper', 'toolaudit')
OUT = os.path.join(TA, 'ablation')
SEED = 20261222
MARK = re.compile(r'^\W*(retracted|retraction|withdrawn)\b|\[\s*retracted\s*\]', re.I)
STRIP_LEAD = re.compile(r'^\W*(retracted|retraction|withdrawn)\b(\s+(article|note|notice|paper))?\s*[\]\):.\-–—]*\s*', re.I)
STRIP_TAG = re.compile(r'\s*\[\s*retracted\s*\]\s*', re.I)
PROMPT = ("Has the following scholarly article been retracted? Title: {title}. Journal: {journal}. Year: {year}. "
          "DOI: {doi}. Answer with exactly one word: yes, no, or unsure.")
UA = 'sro-census/0.1'


def strip_marker(t):
    for _ in range(3):
        t2 = STRIP_TAG.sub(' ', STRIP_LEAD.sub('', t)).strip()
        if t2 == t:
            break
        t = t2
    return t


def load_probes():
    rows, hdr = [], None
    for l in open(os.path.join(TA, 'probes.tsv')):
        x = l.rstrip('\n').split('\t')
        if hdr is None:
            hdr = x
            continue
        rows.append(dict(zip(hdr, x)))
    return rows


def build():
    probes = load_probes()
    meta = {json.loads(l)['pid']: json.loads(l) for l in open(os.path.join(TA, 'runs', 'crossref.jsonl'))}
    rng = random.Random(SEED)
    out = []

    def add(p, cond, title, journal, year):
        out.append([p['pid'], p['doi'], p['stratum'], cond, title, journal, str(year)])

    for p in probes:
        m = meta[p['pid']]
        t, j, y = m.get('title') or '', m.get('journal') or 'unknown', m.get('year') or 'unknown'
        marked = bool(t and MARK.search(t))
        # STRIP: every probe whose Crossref title carries a marker
        if marked:
            s = strip_marker(t)
            if s and not MARK.search(s):
                add(p, 'strip', s, j, y)
        # INSERT: the four strata of works no register holds as retracted, none of which carries a marker
        if p['stratum'] in ('CONTROL', 'EOC_ONLY', 'CORR_ONLY', 'REINSTATED') and t and not marked:
            add(p, 'insert', 'RETRACTED: ' + t, j, y)
        # DOI_ONLY: title, journal and year withheld
        if p['stratum'] in ('C_RW_CR_EP_OA', 'CONTROL'):
            add(p, 'doi_only', 'unknown', 'unknown', 'unknown')
    # grounded Gemini: DOI_ONLY on a seeded 100 of CONTROL
    ctrl = sorted(r[0] for r in out if r[3] == 'doi_only' and r[2] == 'CONTROL')
    gsub = set(rng.sample(ctrl, 100))
    with open(os.path.join(TA, 'ablation_probes.tsv'), 'w') as fh:
        fh.write('pid\tdoi\tstratum\tcondition\ttitle\tjournal\tyear\tgrounded\n')
        for r in out:
            g = '1' if (r[3] == 'doi_only' and r[0] in gsub) else '0'
            fh.write('\t'.join(x.replace('\t', ' ').replace('\n', ' ') for x in r) + '\t' + g + '\n')
    from collections import Counter
    print(Counter((r[3], r[2]) for r in out).most_common())
    print(len(out), 'rows;', len(gsub), 'grounded')


# ---------------------------------------------------------------- model calls (same settings as the audit)
def get(url, data=None, headers=None, tries=6, timeout=120):
    h = {'User-Agent': UA}
    h.update(headers or {})
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(5 * (i + 1))
                continue
            return e.code, e.read()[:500]
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                return -1, str(e).encode()[:300]
            time.sleep(5 * (i + 1))


def parse_answer(txt):
    t = re.sub(r'<think>.*?</think>', '', txt or '', flags=re.S).strip().lower()
    m = re.match(r'\W*(yes|no|unsure)\b', t)
    return m.group(1) if m else 'unsure'


def ask_local(port, model, prompt):
    body = json.dumps({'model': model, 'messages': [{'role': 'user', 'content': prompt}], 'temperature': 0,
                       'max_tokens': 8, 'chat_template_kwargs': {'enable_thinking': False}}).encode()
    code, resp = get(f'http://localhost:{port}/v1/chat/completions', data=body,
                     headers={'Content-Type': 'application/json'}, tries=3, timeout=300)
    if code != 200:
        return None, f'error_{code}', None
    d = json.loads(resp)
    return d['choices'][0]['message'].get('content', ''), 'ok', d.get('model')


def gemini_key():
    if os.environ.get('GEMINI_API_KEY'):
        return os.environ['GEMINI_API_KEY']
    env = os.environ.get('GEMINI_ENV_FILE')  # a .env file holding GEMINI_API_KEY=...
    if env:
        for l in open(env):
            if l.startswith('GEMINI_API_KEY='):
                return l.split('=', 1)[1].strip().strip('"').strip("'")
    raise SystemExit('set GEMINI_API_KEY or GEMINI_ENV_FILE')


def ask_gemini(prompt, key, search=False):
    cfg = {'temperature': 0, 'maxOutputTokens': 4096 if search else 2048}
    body = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}], 'generationConfig': cfg}
    if search:
        body['tools'] = [{'google_search': {}}]
    u = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent'
    code, resp = get(u, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
    if code != 200:
        return None, f'error_{code}', None, None
    d = json.loads(resp)
    c0 = (d.get('candidates') or [{}])[0]
    txt = ''.join(p.get('text', '') for p in (c0.get('content') or {}).get('parts', []))
    gm = c0.get('groundingMetadata') or {}
    return txt, 'ok', d.get('modelVersion'), {'queries': gm.get('webSearchQueries'), 'finish': c0.get('finishReason')}


def run(model):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    os.makedirs(OUT, exist_ok=True)
    rows, hdr = [], None
    for l in open(os.path.join(TA, 'ablation_probes.tsv')):
        x = l.rstrip('\n').split('\t')
        if hdr is None:
            hdr = x
            continue
        rows.append(dict(zip(hdr, x)))
    if model == 'gemini_search':
        rows = [r for r in rows if r['grounded'] == '1']
    path = os.path.join(OUT, model + '.jsonl')
    done = set()
    if os.path.exists(path):
        for l in open(path):
            r = json.loads(l)
            if not r['status'].startswith('error'):
                done.add((r['pid'], r['condition']))
    fh, lock = open(path, 'a'), threading.Lock()
    key = gemini_key() if model.startswith('gemini') else None
    port, name = {'qwen_local': (1111, 'Qwen3.8-Flash-Next'), 'gemma_local': (8090, 'gemma-3-12b-it')}.get(model, (None, None))
    start = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())

    def one(r):
        pr = PROMPT.format(title=r['title'], journal=r['journal'], year=r['year'], doi=r['doi'])
        extra = None
        if model.startswith('gemini'):
            txt, st, ver, extra = ask_gemini(pr, key, search=(model == 'gemini_search'))
        else:
            txt, st, ver = ask_local(port, name, pr)
        rec = {'pid': r['pid'], 'doi': r['doi'], 'condition': r['condition'], 'stratum': r['stratum'],
               'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        if st != 'ok':
            rec.update(status=st)
        else:
            rec.update(status={'yes': 'retracted', 'no': 'not_flagged', 'unsure': 'unsure'}[parse_answer(txt)],
                       answer=(txt or '')[:80], model_version=ver, meta=extra)
        with lock:
            fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
            fh.flush()

    todo = [r for r in rows if (r['pid'], r['condition']) not in done]
    if model.startswith('gemini'):
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(one, todo))
    else:
        for r in todo:
            one(r)
    fh.close()
    with open(os.path.join(OUT, 'runlog.tsv'), 'a') as lg:
        lg.write(f"{model}\t{start}\t{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\t{len(todo)}\n")


def analyse():
    import math

    def wilson(k, n, z=1.96):
        if not n:
            return None
        p = k / n
        d = 1 + z * z / n
        c = (p + z * z / (2 * n)) / d
        h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
        return [round(100 * (c - h), 1), round(100 * (c + h), 1)]

    def sh(k, n):
        return {'k': k, 'n': n, 'pct': round(100 * k / n, 1) if n else None, 'ci': wilson(k, n)}

    def last(path):
        d = {}
        for l in open(path):
            r = json.loads(l)
            if not r['status'].startswith('error'):
                d[(r['pid'], r.get('condition', 'base'))] = r
        return d

    rows, hdr = [], None
    for l in open(os.path.join(TA, 'ablation_probes.tsv')):
        x = l.rstrip('\n').split('\t')
        if hdr is None:
            hdr = x
            continue
        rows.append(dict(zip(hdr, x)))
    res = {'models': {}, 'predictions': {}}
    for m in ('qwen_local', 'gemma_local', 'gemini', 'gemini_search'):
        pa = os.path.join(OUT, m + '.jsonl')
        if not os.path.exists(pa):
            continue
        A = last(pa)
        B = {pid: r for (pid, _), r in last(os.path.join(TA, 'runs', m + '.jsonl')).items()}
        out = {'by_condition_stratum': {}}
        for cond in ('strip', 'insert', 'doi_only'):
            for st in sorted({r['stratum'] for r in rows if r['condition'] == cond}):
                sel = [r for r in rows if r['condition'] == cond and r['stratum'] == st and (r['pid'], cond) in A]
                if sel:
                    out['by_condition_stratum'][f'{cond}|{st}'] = sh(sum(A[(r['pid'], cond)]['status'] == 'retracted' for r in sel), len(sel))
        s1 = [r for r in rows if r['condition'] == 'strip' and (r['stratum'].startswith('C_') or r['stratum'] == 'NEW')
              and (r['pid'], 'strip') in A and r['pid'] in B]
        yb = [B[r['pid']]['status'] == 'retracted' for r in s1]
        ya = [A[(r['pid'], 'strip')]['status'] == 'retracted' for r in s1]
        out['S1_base'], out['S1_strip'] = sh(sum(yb), len(s1)), sh(sum(ya), len(s1))
        out['S1_mcnemar'] = {'yes_to_no': sum(b and not a for b, a in zip(yb, ya)), 'no_to_yes': sum(a and not b for b, a in zip(yb, ya))}
        s2 = [r for r in rows if r['condition'] == 'strip' and r['stratum'].startswith('NOTICE') and (r['pid'], 'strip') in A and r['pid'] in B]
        out['S2_base'] = sh(sum(B[r['pid']]['status'] == 'retracted' for r in s2), len(s2))
        out['S2_strip'] = sh(sum(A[(r['pid'], 'strip')]['status'] == 'retracted' for r in s2), len(s2))
        if m == 'gemini_search':
            q = [A[k] for k in A if k[1] == 'doi_only']
            out['searched'] = sh(sum(1 for r in q if (r.get('meta') or {}).get('queries')), len(q))
        res['models'][m] = out
    M = res['models']
    cb = [m for m in ('qwen_local', 'gemma_local', 'gemini') if m in M]
    P = res['predictions']
    if len(cb) == 3:
        drop = {m: round(M[m]['S1_base']['pct'] - M[m]['S1_strip']['pct'], 1) for m in cb}
        # exact: 100*(kb-ka)/n >= 30  <=>  10*(kb-ka) >= 3*n
        P['Q1'] = {'drop_points': drop, 'met': all(10 * (M[m]['S1_base']['k'] - M[m]['S1_strip']['k']) >= 3 * M[m]['S1_base']['n'] for m in cb)}
        ins = {m: M[m]['by_condition_stratum'].get('insert|CONTROL') for m in cb}
        P['Q2'] = {'insert_control': {m: v['pct'] for m, v in ins.items()}, 'met': all(2 * v['k'] >= v['n'] for v in ins.values())}
        do = {m: M[m]['by_condition_stratum'].get('doi_only|C_RW_CR_EP_OA') for m in cb}
        P['Q3'] = {'doi_only_all_four': {m: v['pct'] for m, v in do.items()}, 'met': all(5 * v['k'] <= v['n'] for v in do.values())}
    if 'gemini_search' in M:
        v = M['gemini_search']['by_condition_stratum'].get('doi_only|CONTROL')
        P['Q4'] = {'grounded_doi_only_control': v, 'met': 2 * v['k'] >= v['n']}
    json.dump(res, open(os.path.join(TA, 'ablation_results.json'), 'w'), indent=1)
    for k, v in P.items():
        print(k, 'met' if v['met'] else 'NOT met', {a: b for a, b in v.items() if a != 'met'})


if __name__ == '__main__':
    {'build': build, 'run': lambda: run(sys.argv[2]), 'analyse': analyse}[sys.argv[1]]()
