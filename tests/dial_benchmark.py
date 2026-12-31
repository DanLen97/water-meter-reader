"""Reproducible, synthetic-only benchmark (run from repository root).

No camera, I/O, network, NumPy or model dependencies.
"""
import json
import math
import random
import resource
import statistics
import time

from PIL import Image, ImageDraw, ImageFilter
from reader.dials import DialCalibration, recognize_dial

def scene(seed, category):
    rng=random.Random(seed)
    w,h=rng.randint(136,190),rng.randint(135,184)
    cx,cy=w/2+rng.uniform(-5,5),h/2+rng.uniform(-5,5)
    radius=min(cx,cy,w-1-cx,h-1-cy)-rng.uniform(4,8)
    quantum=rng.choice((100,1000,10000))
    resolution=quantum//rng.choice((1,1,2))
    n=10*quantum//resolution
    cell=360/n
    target=rng.randrange(n)*resolution
    zero=rng.uniform(0,359)
    clockwise=rng.choice((False,True))
    phase=(target//resolution+.5+rng.uniform(-.11,.11))*cell
    if category=="boundary":
        phase=(target//resolution*cell+rng.choice((-1,1))*rng.uniform(.1,2))%360
    theta=(zero+phase*(1 if clockwise else -1))%360
    actual=target if category in ("clear","moderate") else None
    scale=3
    c=(cx*scale,cy*scale);r=radius*scale
    def point(a,length):
        return c[0]+math.sin(math.radians(a))*length,c[1]-math.cos(math.radians(a))*length
    bg=rng.choice(((220,226,210),(228,216,218),(207,218,233),(232,225,199)))
    im=Image.new("RGB",(w*scale,h*scale),bg)
    draw=ImageDraw.Draw(im)
    draw.ellipse((c[0]-r,c[1]-r,c[0]+r,c[1]+r),outline=(63,65,58),width=2*scale)
    for i in range(40):
        a=zero+i*9
        draw.line((point(a,r*.86),point(a,r*.97)),fill=(85,73,64),width=scale)
    ink=rng.choice(((33,40,44),(125,31,43),(48,72,29)))
    def pointer(a):
        draw.line((c,point(a,r*.90)),fill=ink,width=rng.randint(3,5)*scale)
    if category!="missing":
        # Adversarial case is an indistinguishable radial stain, not a needle.
        pointer(theta)
    if category=="double":pointer(theta+rng.choice((60,90,120,180)))
    draw.ellipse((c[0]-8,c[1]-8,c[0]+8,c[1]+8),fill=(83,80,74))
    if category in ("glare","occluded"):
        x,y=point(theta,r*.52);q=r*.20
        draw.ellipse((x-q,y-q,x+q,y+q),fill=(255,255,255) if category=="glare" else bg)
    im=im.resize((w,h),Image.Resampling.LANCZOS)
    if category=="moderate":
        im=im.filter(ImageFilter.GaussianBlur(rng.uniform(.4,.9)))
    zp=point(zero,r*.95)
    return im,DialCalibration((cx+rng.uniform(-.45,.45),cy+rng.uniform(-.45,.45)),
                              (zp[0]/scale,zp[1]/scale),clockwise,quantum,resolution),actual,theta

def benchmark(n=35):
    classes={}
    for i,category in enumerate(("clear","moderate","boundary","glare","occluded","missing","double","stain")):
        counts=dict(correct=0,rejected=0,incorrect_candidate=0,expected_candidate=0)
        times=[]
        for j in range(n):
            im,cal,expected,_=scene(3782291+i*100000+j,category)
            start=time.perf_counter();obs=recognize_dial(im,cal);times.append((time.perf_counter()-start)*1000)
            counts["expected_candidate"]+=expected is not None
            if obs.contribution_ml is None:counts["rejected"]+=1
            elif obs.contribution_ml==expected:counts["correct"]+=1
            else:counts["incorrect_candidate"]+=1
        classes[category]={**counts,"median_ms":round(statistics.median(times),2),
                           "p95_ms":round(statistics.quantiles(times,n=20,method="inclusive")[-1],2)}
    return {"seed":3782291,"scenes_per_class":n,"results":classes,
            "peak_rss_mib":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,2)}
if __name__=="__main__":
    print(json.dumps(benchmark(),indent=2))
