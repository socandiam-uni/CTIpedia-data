import re, sys, collections
path = sys.argv[1]
txt = open(path, encoding='utf-8', errors='replace').read()
entries = re.split(r'\n(?=@\w+\s*\{)', txt)
recs = []
def field(e, name):
    m = re.search(r'(?im)^\s*' + name + r'\s*=\s*', e)
    if not m: return ''
    i = m.end()
    if i >= len(e): return ''
    ch = e[i]
    if ch == '{':
        depth = 0; j = i
        while j < len(e):
            if e[j] == '{': depth += 1
            elif e[j] == '}':
                depth -= 1
                if depth == 0: break
            j += 1
        return e[i+1:j]
    if ch == '"':
        j = e.find('"', i+1); return e[i+1:j]
    m2 = re.match(r'([^,\n]+)', e[i:]); return m2.group(1) if m2 else ''
for e in entries:
    if not re.match(r'\s*@\w+\s*\{', e): continue
    t = re.sub(r'[{}\s]+', ' ', field(e, 'title')).strip()
    a = re.sub(r'[{}\s]+', ' ', field(e, 'abstract')).strip()
    k = re.sub(r'[{}\s]+', ' ', field(e, 'keywords')).strip()
    y = re.search(r'(\d{4})', field(e, 'year') or field(e, 'date') or '')
    recs.append(dict(t=t, a=a, k=k, y=int(y.group(1)) if y else None))
print('records', len(recs))
yc = collections.Counter(r['y'] for r in recs if r['y'])
for y in range(2010, 2027): print(y, yc.get(y, 0))
print('missing year', sum(1 for r in recs if not r['y']))
rev = re.compile(r'\b(survey|review|systematic|SoK|systematization|mapping study|state[- ]of[- ]the[- ]art|overview|literature)\b', re.I)
revtitle = [r for r in recs if rev.search(r['t'])]
print('title review-like', len(revtitle))
strict = re.compile(r'\b(survey|review|SoK|systematization of knowledge|systematic mapping|mapping study)\b', re.I)
st = [r for r in recs if strict.search(r['t'])]
print('title survey/review/SoK/mapping', len(st))
cti_kw = re.compile(r'threat intelligence|\bCTI\b', re.I)
st_cti = [r for r in st if cti_kw.search(r['t'] + ' ' + r['a'] + ' ' + r['k'])]
print('  ... of which mention threat intelligence/CTI in T/A/K', len(st_cti))
st_cti_title = [r for r in st if cti_kw.search(r['t'])]
print('  ... of which have threat intelligence/CTI in title', len(st_cti_title))
yc2 = collections.Counter(r['y'] for r in st_cti if r['y'])
print('  survey-like CTI by year', sorted(yc2.items()))
ti_any = [r for r in recs if cti_kw.search(r['t'] + ' ' + r['a'] + ' ' + r['k'])]
print('records mentioning threat intelligence/CTI in T/A/K', len(ti_any))
ti_title = [r for r in recs if cti_kw.search(r['t'])]
print('records with threat intelligence/CTI in title', len(ti_title))
yc3 = collections.Counter(r['y'] for r in ti_title if r['y'])
print('  CTI-title by year', [(y, yc3.get(y,0)) for y in range(2012, 2026)])
llm = re.compile(r'large language model|\bLLMs?\b|GPT|generative AI|ChatGPT', re.I)
l = [r for r in recs if llm.search(r['t'] + ' ' + r['a'] + ' ' + r['k'])]
print('records mentioning LLM/GPT/genAI in T/A/K', len(l), sorted(collections.Counter(r['y'] for r in l if r['y']).items()))
dfn = re.compile(r'\b(defin(e|es|ed|ition|itions)|conceptuali[sz]|what is)\b', re.I)
d = [r for r in ti_title if dfn.search(r['t'])]
print('CTI-title records with define/definition/conceptualise/what is in title', len(d))
for r in d[:40]: print('   ', r['y'], r['t'][:110])
print('=== CTI-title reviews (72) ===')
for r in sorted(st_cti_title, key=lambda r: (r['y'] or 0)):
    print('  ', r['y'], r['t'][:140])
both = [r for r in recs if llm.search(r['t'] + ' ' + r['a'] + ' ' + r['k']) and cti_kw.search(r['t'] + ' ' + r['a'] + ' ' + r['k'])]
print('LLM & CTI (T/A/K):', len(both), sorted(collections.Counter(r['y'] for r in both if r['y']).items()))
concept = re.compile(r'\b(concept\w*|defin\w*|terminolog\w*|theor\w*|understanding|what is|meaning|nature of|rethinking|re-thinking|product without|in pursuit)\b', re.I)
c = [r for r in ti_title if concept.search(r['t']) and not re.search(r'software[- ]defined', r['t'], re.I)]
print('CTI-title with conceptual signal (excl. software-defined):', len(c))
for r in sorted(c, key=lambda r: (r['y'] or 0)): print('   ', r['y'], r['t'][:120])
print('sum CTI-title 2015-2020:', sum(yc3.get(y,0) for y in range(2015,2021)), ' 2025:', yc3.get(2025,0), ' 2024:', yc3.get(2024,0))
print('sum all records 2015-2020:', sum(yc.get(y,0) for y in range(2015,2021)), ' 2025:', yc.get(2025,0))
print('=== refine reviews ===')
notlit = re.compile(r'SANS|Global Survey|FINDS|survey of Mexican', re.I)
lit = [r for r in st_cti_title if not notlit.search(r['t'])]
# dedupe by normalized title
seen=set(); lit2=[]
for r in lit:
    key=re.sub(r'\W+','',r['t'].lower())
    if key in seen: continue
    seen.add(key); lit2.append(r)
print('literature reviews with CTI in title (deduped, excl. practitioner questionnaires):', len(lit2))
print(' by year', sorted(collections.Counter(r['y'] for r in lit2).items()))
dd = re.compile(r"(?:defin\w*|concept\w*|terminolog\w*)", re.I)
for r in lit2:
    hits = dd.findall(r['a'])
    if hits: print('  ', r['y'], r['t'][:90], '| abstract hits:', sorted(set(h.lower() for h in hits))[:6])
