import os
import re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bibstats.py')).read().split("print('records', len(recs))")[0])
cti_kw = re.compile(r'threat intelligence|\bCTI\b', re.I)
strict = re.compile(r'\b(survey|review|SoK|systematization of knowledge|systematic mapping|mapping study)\b', re.I)
notlit = re.compile(r'SANS|Global Survey|FINDS|survey of Mexican', re.I)
seen=set(); lit=[]
for r in recs:
    if strict.search(r['t']) and cti_kw.search(r['t']) and not notlit.search(r['t']):
        k=re.sub(r'\W+','',r['t'].lower())
        if k in seen: continue
        seen.add(k); lit.append(r)
print('n', len(lit), 'with abstract', sum(1 for r in lit if len(r['a'])>100))
cats = [
 ('AI/ML/LLM/NLP', r'artificial intelligence|\bAI\b|AI-|machine learning|\bLLMs?\b|large language|NLP|natural language|deep learning|federated|bio-inspired|transfer learning|explainable|generative|named entity|mining|extraction|Ai/Ml'),
 ('Sharing/exchange/blockchain', r'shar|exchange|blockchain'),
 ('Sector/infrastructure', r'IoT|IoMT|health|banking|\bbank|cloud|industrial|\bICS\b|SCADA|embedded|mobile|Industry 4\.0|energy|patient|resource constrained'),
 ('Sources (dark web, honeypots)', r'dark|hacker|honeypot|OSINT'),
 ('Detection/IDS/malware', r'intrusion|malware|ransomware|detection'),
]
cnt=collections.Counter(); assign={}
for r in lit:
    c='General/organisational/other'
    for name,pat in cats:
        if re.search(pat, r['t'], re.I): c=name; break
    cnt[c]+=1; assign.setdefault(c,[]).append(r)
for c,n in cnt.most_common(): print(f'{n:3d}  {c}')
for c in assign:
    print('==',c)
    for r in sorted(assign[c], key=lambda r:r['y'] or 0): print('   ', r['y'], r['t'][:110])
