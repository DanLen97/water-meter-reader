"""Paired context preparation benchmark, synthetic only (no camera/store/model).

Run from repo root: PYTHONPATH=. python3 tests/preparation_performance.py
Pass --method cached or uncached in separate processes to measure their peak RSS.
No timing assertion depends on hardware; paired exact image/result parity required.
"""
import argparse
from collections import defaultdict
from contextlib import ExitStack
import json
import statistics
import time
from unittest.mock import patch

from PIL import Image,ImageDraw
from reader import alignment,phase_runtime as pr
from test_alignment import frame,moved
from test_preparation_cache import jpeg,config,old_transform


def summarize(values):
    ordered=sorted(values)
    return {"p50_ms":round(statistics.median(ordered),2),
            "p95_ms":round(ordered[max(0,(95*len(ordered)+99)//100-1)],2)}


def peak_rss_bytes():
    try:
        import resource,sys
        value=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(value if sys.platform=="darwin" else value*1024)
    except ImportError:
        # Windows PROCESS_MEMORY_COUNTERS (working set peak, not cumulative).
        import ctypes
        from ctypes import wintypes
        class Memory(ctypes.Structure):
            _fields_=[("cb",wintypes.DWORD),("PageFaultCount",wintypes.DWORD)]+[
                (name,ctypes.c_size_t) for name in (
                 "PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage",
                 "QuotaPagedPoolUsage","QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage",
                 "PagefileUsage","PeakPagefileUsage")]
        data=Memory();data.cb=ctypes.sizeof(data)
        get=ctypes.windll.psapi.GetProcessMemoryInfo
        get.argtypes=[wintypes.HANDLE,ctypes.POINTER(Memory),wintypes.DWORD]
        get.restype=wintypes.BOOL
        current=ctypes.windll.kernel32.GetCurrentProcess
        current.restype=wintypes.HANDLE
        return int(data.PeakWorkingSetSize) if get(current(),ctypes.byref(data),data.cb) else None


def run(method="both"):
    methods=("uncached","cached") if method=="both" else (method,)
    times={m:defaultdict(list) for m in methods}
    accepted={m:0 for m in methods}
    count=0
    with patch.object(pr,"_REFERENCE_ALIGNMENT_CACHE",pr._ReferenceAlignmentCache()):
        for i in range(4):
            im=frame(7141+i).resize((1600,1200),Image.Resampling.BICUBIC)
            reference=jpeg(im)
            shifted=jpeg(moved(im,dx=5,dy=-3,angle=.5))
            glare=im.copy();ImageDraw.Draw(glare).rectangle((850,740,1550,1150),fill="white")
            observations=(reference,shifted,reference,shifted,jpeg(glare),jpeg(moved(im,dx=100)))
            for angle in (0,-14000):
                cfg=config(reference,angle)
                for observation in observations:
                    count+=1;outcomes={}
                    order=methods if count%2 else tuple(reversed(methods))
                    for m in order:
                        stages=defaultdict(float)
                        def wrap(name,func):
                            def call(*args,**kwargs):
                                t=time.perf_counter()
                                try:return func(*args,**kwargs)
                                finally:stages[name]+=(time.perf_counter()-t)*1000
                            return call
                        orig_orient=pr.oriented_image
                        orig_static=alignment._prepare_alignment_reference
                        orig_align=pr.align_reference
                        original_warp=pr._resample_aligned
                        def oriented(ref,*args,**kwargs):
                            # Both arguments can be literally the same immutable
                            # object on static frames. Count per invocation instead.
                            return wrap("orientation",orig_orient)(ref,*args,**kwargs)
                        def search(*args,**kwargs):
                            before=stages["static_reference"]
                            t=time.perf_counter()
                            try:return orig_align(*args,**kwargs)
                            finally:stages["observation_registration"]+=(time.perf_counter()-t)*1000-(stages["static_reference"]-before)
                        def full_reference(ref,cfg,fr,geometry,builder,masks):
                            return pr.oriented_image(ref,cfg["orientation"])
                        with ExitStack() as stack:
                            stack.enter_context(patch.object(pr,"oriented_image",oriented))
                            stack.enter_context(patch.object(pr,"_prepare_alignment_reference",wrap("static_reference",orig_static)))
                            stack.enter_context(patch.object(alignment,"_prepare_alignment_reference",wrap("static_reference",orig_static)))
                            stack.enter_context(patch.object(pr,"align_reference",search))
                            stack.enter_context(patch.object(pr,"_resample_aligned",wrap("full_warp",old_transform if m=="uncached" else original_warp)))
                            if m=="uncached":
                                stack.enter_context(patch.object(pr,"_cached_reference_alignment",full_reference))
                            t=time.perf_counter();cpu=time.process_time()
                            result,aligned,plan=pr.align_window_observation(reference,observation,cfg)
                            stages["wall"]=(time.perf_counter()-t)*1000
                            stages["cpu"]=(time.process_time()-cpu)*1000
                        for key in ("orientation","static_reference","observation_registration","full_warp","wall","cpu"):
                            times[m][key].append(stages[key])
                        accepted[m]+=result.accepted
                        outcomes[m]=(result,aligned.tobytes() if aligned else None,plan)
                    if method=="both":
                        assert outcomes["uncached"]==outcomes["cached"],(i,angle,observation.digest)
    return {"frames":count,"accepted":accepted,"exact_result_and_pixel_parity":True if method=="both" else None,
            "peak_process_rss_bytes":peak_rss_bytes(),
            **{m:{name:summarize(values) for name,values in times[m].items()} for m in methods}}


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--method",choices=("both","cached","uncached"),default="both")
    print(json.dumps(run(parser.parse_args().method),indent=2))
