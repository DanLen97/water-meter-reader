"""Licensed crop preprocessing for the original V1 and V2 experiments."""
from pathlib import Path
import datetime as dt
import hashlib
import io
import re
import numpy as np
from PIL import Image
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
def bucket(s):return int(hashlib.sha256(s.encode()).hexdigest()[:8],16)%100
def choose(b):return 'train' if b<70 else 'val' if b<85 else 'test'
def wheel_data():
    rows=pq.read_table(ROOT/'datasets/badger-55/slots.parquet').to_pylist()
    groups={k:[] for k in ['train','val','test']}
    # No overlapping days for ordinary frames. For the single platinum revolution,
    # use disjoint contiguous angle/time blocks within each digit, discarding borders.
    # This still measures same-meter interpolation, not another meter.
    for a in rows:
        day=a['captured_at'][:10]
        if a['tier']=='platinum':
            f=float(a['theta_deg'])/36%1
            if .56<=f<.64 or .76<=f<.84: continue
            split='train' if f<.56 else 'val' if f<.76 else 'test'
            # Stagger across digits to prevent holding out the same phase everywhere.
            d=int(float(a['theta_deg'])/36)%10
            if d%3==1:
                if f<.16:split='test'
                elif .16<=f<.24:continue
                elif f<.36:split='val'
                elif f<.44:continue
                else:split='train'
            elif d%3==2:
                if .34<=f<.50:split='test'
                elif .50<=f<.58 or .12<=f<.20 or .32<=f<.34:continue
                elif .20<=f<.32:split='val'
                else:split='train'
            target=int(round(float(a['theta_deg'])/3.6))%100
        else:
            # Exclude gold on platinum burst's calendar day to avoid accidental leakage.
            if day=='2026-05-10':continue
            split=choose(bucket(day))
            if a['mechanism']=='geneva':target=int(a['digit'])*10
            else:target=int(round(float(a['theta_deg'])/3.6))%100
        with Image.open(io.BytesIO(a['image_bytes'])) as im:
            cell=np.asarray(im.convert('RGB').resize((32,48),Image.Resampling.BILINEAR),np.uint8).min(axis=2)
        groups[split].append((cell[None],target,a['tier'],a['mechanism'],a['frame'],day))
    return groups

def collect():
    root=ROOT/'datasets/nliaudat-licensed'; seen={}; conflicts=set(); allrows=[]
    for p in (root / (name + '.parquet') for name in ('GWF_watermeter', 'real_integra', 'real_integra_bad_predictions')):
        for r in pq.read_table(p).to_pylist():
            b=r['image']['bytes']; h=hashlib.sha256(b).hexdigest(); k=int(r['label100'])
            if h in seen:
                if seen[h]!=k:conflicts.add(h)
                continue
            seen[h]=k; a=np.asarray(Image.open(io.BytesIO(b)).convert('RGB').resize((32,48),Image.Resampling.BILINEAR),np.uint8).min(axis=2)
            matches=re.findall(r'(?<!\d)(1\d{9})(?!\d)',r['file_name'])
            day=dt.datetime.fromtimestamp(int(matches[-1]),dt.timezone.utc).date().isoformat() if matches else 'missing'
            allrows.append((a[None],k,p.stem,day,h))
    groups={k:[] for k in ('train','val','test','gwf')}
    for r in allrows:
        if r[-1] in conflicts:continue
        if r[2]=='GWF_watermeter':groups['gwf'].append(r);continue
        b=int(hashlib.sha256(r[3].encode()).hexdigest()[:8],16)%100
        groups['train' if b<75 else 'val' if b<88 else 'test'].append(r)
    print('deduplicated', {k:len(v) for k,v in groups.items()},'conflicting hashes excluded',len(conflicts),flush=True)
    return groups
