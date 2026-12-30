"""Reproducible synthetic registration, no hardware or camera calls."""
import json, random, resource, statistics, time
from PIL import Image,ImageDraw,ImageFilter
from reader.alignment import align_reference
from test_alignment import frame,moved,VARIABLE

def run(n=12):
    rng=random.Random(826104)
    results={}
    for i,kind in enumerate(("small","moderate","excess_motion","flat","repeated","different","glare")):
        count={"matched":0,"wrong_transform":0,"rejected":0,"false_eligible":0}
        times=[]
        for j in range(n):
            ref=frame(722041+i*100000+j);c=ref.copy()
            dx=dy=angle=0
            if kind in ("small","moderate"):
                dx=rng.uniform(-6,6);dy=rng.uniform(-5,5)
                angle=rng.uniform(-1.6,1.6)
                ImageDraw.Draw(c).rectangle((240,170,399,309),fill=(240,70,30))
                c=moved(c,dx=dx,dy=dy,angle=angle)
                if kind=="moderate":
                    c=c.filter(ImageFilter.GaussianBlur(.60))
            elif kind=="excess_motion":
                dx=rng.choice((-1,1))*rng.randint(19,31);angle=rng.uniform(-4,4)
                c=moved(c,dx=dx,angle=angle)
            elif kind=="flat":
                ref=Image.new("RGB",ref.size,(180,180,180));c=ref.copy()
            elif kind=="repeated":
                ref=Image.new("RGB",ref.size,"white");d=ImageDraw.Draw(ref)
                step=rng.choice((8,12,16,20))
                for x in range(0,640,step):
                    for y in range(0,480,step):
                        d.rectangle((x,y,x+step//2-1,y+step//2-1),fill="black")
                c=ref.copy()
            elif kind=="different":
                c=frame(123456+j)
            elif kind=="glare":
                ImageDraw.Draw(c).rectangle((0,0,rng.randint(280,380),480),fill="white")
            start=time.perf_counter()
            result=align_reference(ref,c,variable_rects=(VARIABLE,))
            times.append((time.perf_counter()-start)*1000)
            if not result.accepted:
                count["rejected"]+=1
            elif kind in ("small","moderate"):
                if abs(result.dx-dx)<=2 and abs(result.dy-dy)<=2 and abs(result.clockwise_degrees-angle)<=.75:
                    count["matched"]+=1
                else:
                    count["wrong_transform"]+=1
            else:
                count["false_eligible"]+=1
        results[kind]={**count,"median_ms":round(statistics.median(times),2),"max_ms":round(max(times),2)}
    return {"scenes_per_condition":n,"results":results,"peak_rss_mib":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,2)}
if __name__=="__main__":
    print(json.dumps(run(),indent=2))
