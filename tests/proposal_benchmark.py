"""Synthetic proposal coverage and false suggestions; not hardware accuracy."""
import json
import random
import resource
import statistics
import time
from PIL import Image,ImageDraw,ImageFilter
from reader.proposals import ProposalReference,upright_digest,propose_regions

def scene(seed,condition):
    rng=random.Random(seed)
    w,h=rng.randint(590,720),rng.randint(430,545)
    bg=rng.choice(((192,186,178),(170,184,197),(208,203,185),(198,198,198)))
    black=(24,31,37);white=(237,239,231)
    im=Image.new("RGB",(w,h),bg);d=ImageDraw.Draw(im)
    t=[]
    if condition!="blank":
        count=rng.randint(4,8);dw=rng.randint(31,42);dh=rng.randint(47,64);gap=rng.randint(6,10)
        width=count*(dw+gap)
        x=rng.randint(42,w-width-42)
        y=rng.randint(42,115) if seed%2 else rng.randint(h-150,h-100)
        d.rounded_rectangle((x-5,y-5,x+width,y+dh+5),radius=4,fill=black)
        for i in range(count):
            a=x+i*(dw+gap)
            d.rectangle((a,y,a+dw-1,y+dh-1),fill=white)
            d.text((a+dw//3,y+dh//4),str(rng.randrange(10)),font_size=int(dh*.48),fill=black)
            t.append(("digit",(a,y,a+dw,y+dh)))
        for i in range(rng.randrange(5)):
            r=rng.randint(31,42)
            cx=80+i*(w-160)//3+rng.randint(-9,9)
            cy=(h-115 if y<200 else 100)+rng.randint(-18,18)
            d.ellipse((cx-r,cy-r,cx+r,cy+r),fill=white,outline=black,width=4)
            d.line((cx,cy,cx+r//2,cy-r//2),fill=black,width=4)
            t.append(("dial",(cx-r,cy-r,cx+r+1,cy+r+1)))
        if condition=="glare":
            d.ellipse((x-12,y-8,x+width*.62,y+dh+8),fill="white")
        if condition=="impostor":
            # Distinct but physically indistinguishable dial-shaped distractor.
            cx=rng.randint(80,w-80);cy=h//2;r=35
            d.ellipse((cx-r,cy-r,cx+r,cy+r),fill=white,outline=black,width=4)
            d.line((cx,cy,cx+20,cy-20),fill=black,width=4)
    if condition in ("clutter","blank","glare"):
        for i in range(10):
            d.text((rng.randint(15,w-65),rng.randint(15,h-30)),str(rng.randrange(10000)),fill=black)
        for i in range(3):
            a,b=rng.randint(15,w-40),rng.randint(15,h-40)
            d.ellipse((a,b,a+26,b+26),outline=black,width=3)
    # Frozen holdout has varied dimensions and residual translation+small roll.
    if condition=="rotate":
        import math
        angle=rng.choice((-4,-3,3,4))
        im=im.rotate(angle,expand=True,fillcolor=bg,resample=Image.Resampling.BILINEAR)
        c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
        w1,h1=im.size
        t1=[]
        for k,(a,b,r,z) in t:
            pts=[((xx-w/2)*c+(yy-h/2)*s+w1/2,-(xx-w/2)*s+(yy-h/2)*c+h1/2) for xx in (a,r) for yy in (b,z)]
            t1.append((k,(min(p[0] for p in pts),min(p[1] for p in pts),max(p[0] for p in pts),max(p[1] for p in pts))))
        t=t1
    im=im.filter(ImageFilter.GaussianBlur(rng.uniform(.25,.65)))
    w,h=im.size
    return im,[(k,(a/w*1e6,b/h*1e6,r/w*1e6,z/h*1e6)) for k,(a,b,r,z) in t]

def overlap(a,b):
    common=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
    area=lambda c:(c[2]-c[0])*(c[3]-c[1])
    return common/(area(a)+area(b)-common)

def run(n=30):
    results={}
    for i,condition in enumerate(("clear","rotate","clutter","glare","blank","impostor")):
        counts={k:dict(expected=0,proposed=0,matched=0,iou_sum=0) for k in ("digit","dial")}
        complete=empty=0;times=[]
        for j in range(n):
            im,truth=scene(6627783+i*100000+j,condition)
            start=time.perf_counter()
            batch=propose_regions(im,ProposalReference(upright_digest(im),(0,0),1,"a"*64,2))
            times.append((time.perf_counter()-start)*1000)
            empty+=not batch.regions;perfect=True
            assert all(not r.confirmed for r in batch.regions)
            for k,c in counts.items():
                target=[r for kind,r in truth if kind==k]
                produced=[(x,y,x+w,y+h) for r in batch.regions if r.kind==k for x,y,w,h in [r.rect]]
                pairs=sorted(((overlap(a,b),i,j) for i,a in enumerate(target) for j,b in enumerate(produced)),reverse=True)
                ts=set();ps=set()
                for v,i,j in pairs:
                    if v<.5 or i in ts or j in ps:
                        continue
                    ts.add(i);ps.add(j);c["iou_sum"]+=v
                c["expected"]+=len(target);c["proposed"]+=len(produced);c["matched"]+=len(ts)
                perfect &= len(ts)==len(target)==len(produced)
            complete+=perfect
        results[condition]={"complete":complete,"abstain":empty,"regions":counts,
                            "median_ms":round(statistics.median(times),2),
                            "p95_ms":round(statistics.quantiles(times,n=20,method="inclusive")[-1],2)}
    return {"scenes_per_condition":n,"results":results,"peak_rss_mib":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,2)}
if __name__=="__main__":
    print(json.dumps(run(),indent=2))
