"""Paired scalar/vectorized registration benchmark. Synthetic data only.

Run with PYTHONPATH=. python3 tests/alignment_performance.py.
No assertions about hardware performance; exact numerical parity is required.
"""
import json
import random
import statistics
import time
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFilter
from reader.alignment import align_reference
from test_alignment import frame, moved, VARIABLE, scalar_samples


def summarize(values):
    ordered=sorted(values)
    return {"p50_ms":round(statistics.median(ordered),2),
            "p95_ms":round(ordered[max(0,(95*len(ordered)+99)//100-1)],2)}


def run():
    rng=random.Random(826104)
    pairs=[]
    for i in range(12):
        ref=frame(i+111)
        for _ in range(3):
            pairs.append((ref,moved(ref,dx=rng.uniform(-18,18),
                                    dy=rng.uniform(-14,14),angle=rng.uniform(-4,4))))
    for i in range(4):
        ref=frame(722041+i); glare=ref.copy()
        ImageDraw.Draw(glare).rectangle((345,305,635,475),fill="white")
        pairs.append((ref,glare))
    # Additional rejection and variable-content / blur coverage.
    ref=frame(812819)
    changed=ref.copy();ImageDraw.Draw(changed).rectangle((240,170,399,309),fill=(240,70,30))
    pairs.extend(((ref,moved(changed.filter(ImageFilter.GaussianBlur(.60)),dx=5,angle=1.5)),
                  (ref,frame(123456)),(Image.new("RGB",ref.size,"gray"),Image.new("RGB",ref.size,"gray"))))
    repeated=Image.new("RGB",ref.size,"white");d=ImageDraw.Draw(repeated)
    for x in range(0,640,12):
        for y in range(0,480,12):
            d.rectangle((x,y,x+5,y+5),fill="black")
    pairs.append((repeated,repeated.copy()))
    timings={"scalar":[],"vector":[]};cpu={"scalar":[],"vector":[]}
    accepted=0
    for i,(ref,obs) in enumerate(pairs):
        results={}
        order=("scalar","vector") if i%2==0 else ("vector","scalar")
        for method in order:
            t=time.perf_counter();c=time.process_time()
            if method=="scalar":
                with patch("reader.alignment._bilinear_samples",scalar_samples):
                    result=align_reference(ref,obs,variable_rects=(VARIABLE,))
            else:
                result=align_reference(ref,obs,variable_rects=(VARIABLE,))
            timings[method].append((time.perf_counter()-t)*1000)
            cpu[method].append((time.process_time()-c)*1000)
            results[method]=result
        assert results["scalar"]==results["vector"],(i,results)
        accepted+=results["vector"].accepted
    return {"pairs":len(pairs),"accepted":accepted,"exact_result_parity":True,
            **{name:{"wall":summarize(timings[name]),"cpu":summarize(cpu[name])} for name in timings}}


if __name__=="__main__":
    print(json.dumps(run(),indent=2))
