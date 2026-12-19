#!/usr/bin/env python3
from __future__ import annotations
import argparse, json
from pathlib import Path
from typing import Any
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

MAX_CELL=32000

def read_jsonl(path:Path):
    rows=[]
    with path.open('r',encoding='utf-8-sig',errors='replace') as f:
        for n,line in enumerate(f,1):
            if not line.strip():continue
            try:o=json.loads(line)
            except Exception as e:o={'_line_no':n,'_parse_error':str(e),'_raw':line.rstrip()}
            rows.append(o if isinstance(o,dict) else {'value':o})
    return rows

def cv(v:Any,full_text:str|None=None):
    """Cell value; a text over MAX_CELL characters is cut with a marker that says how much is
    shown and where the full text is (rc4, F17: in the pilot the Phase-3 packet report cut the
    packet of 25 rows at 32,000 characters, marked only with '[TRUNCATED]')."""
    if v is None or isinstance(v,(str,int,float,bool)):
        s=v
    else:s=json.dumps(v,ensure_ascii=False,sort_keys=True,default=str)
    if isinstance(s,str) and len(s)>MAX_CELL:
        where=f'full text: {full_text}' if full_text else 'full value in the source JSONL'
        return s[:MAX_CELL]+f'…[TRUNCATED: {MAX_CELL:,} of {len(s):,} characters shown; {where}]'
    return s


def is_truncated(v:Any)->bool:
    if v is None or isinstance(v,(int,float,bool)):return False
    s=v if isinstance(v,str) else json.dumps(v,ensure_ascii=False,sort_keys=True,default=str)
    return len(s)>MAX_CELL

def main():
    ap=argparse.ArgumentParser(description='Create a readable top-level XLSX report from JSONL.')
    ap.add_argument('--input-jsonl',required=True);ap.add_argument('--output-xlsx',required=True);ap.add_argument('--sheet-name',default='report')
    ap.add_argument('--full-text-dir',default=None,help='Directory with <record_id>.txt holding the full text of long cells (e.g. the prompts/ folder of a packet export)')
    a=ap.parse_args();rows=read_jsonl(Path(a.input_jsonl));keys=[];seen=set()
    full_dir=Path(a.full_text_dir).resolve() if a.full_text_dir else None
    for r in rows:
        cut=sorted(str(k) for k,v in r.items() if is_truncated(v))
        if cut:r['_truncated_fields']=';'.join(cut)
    preferred=['record_id','title','_truncated_fields','year','doi','packet_chars','atom_count','evidence_atom_ids']
    allkeys={str(k) for r in rows for k in r}
    for k in preferred:
        if k in allkeys:keys.append(k);seen.add(k)
    keys+=sorted(allkeys-seen)
    wb=Workbook();ws=wb.active;ws.title=a.sheet_name[:31];ws.freeze_panes='A2'
    for c,k in enumerate(keys,1):
        x=ws.cell(1,c,k);x.font=Font(bold=True,color='FFFFFF');x.fill=PatternFill('solid',fgColor='1F4E78');x.alignment=Alignment(wrap_text=True)
    for ri,r in enumerate(rows,2):
        txt=None
        if full_dir is not None and r.get('record_id'):
            cand=full_dir/f"{r['record_id']}.txt"
            txt=str(cand) if cand.exists() else None
        for ci,k in enumerate(keys,1):
            ws.cell(ri,ci,cv(r.get(k),txt)).alignment=Alignment(wrap_text=True,vertical='top')
    if keys:ws.auto_filter.ref=f'A1:{get_column_letter(len(keys))}{max(1,len(rows)+1)}'
    for i,k in enumerate(keys,1):ws.column_dimensions[get_column_letter(i)].width=50 if k=='title' else 36 if any(x in k.lower() for x in ['packet','atom','evidence','reason','notes']) else 20
    out=Path(a.output_xlsx);out.parent.mkdir(parents=True,exist_ok=True);wb.save(out)
    print(json.dumps({'input':str(Path(a.input_jsonl).resolve()),'rows':len(rows),'rows_with_truncated_cells':sum(1 for r in rows if r.get('_truncated_fields')),'output':str(out.resolve())},indent=2))
if __name__=='__main__':main()
