"""Original independent phase/carry-domain expansion; no external model or prediction used."""
from pathlib import Path
import math,sys,time,json
import numpy as np
from PIL import Image,ImageDraw,ImageFilter,ImageOps
import torch
from torch.nn import functional as F
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import train_original_strip as base
from font_source import font,FONT_SPLITS
from licensed_crops import wheel_data,collect
W,H,G=base.W,base.H,base.G
OUT=ROOT/'artifacts/original-strip-rollover-v2'
def cylinder(r,split):
 n=int(r.choice([5,6,7,8,8,8,9]));pitch=float(r.uniform(W*.72/n,W*.92/n))
 start=(W-(n-1)*pitch)/2+r.uniform(-10,10);cy=float(r.uniform(43,54));hh=int(r.integers(43,76));ww=int(pitch*r.uniform(.70,.98))
 bg,fg=base.gray_background(r)
 canvas=Image.new('L',(W,H),int(np.clip(bg+r.uniform(-65,45),0,255)))
 digits=list(map(int,r.integers(0,10,n)))
 fractions=np.zeros(n)
 mode=int(r.integers(0,4))
 if mode==0: # one rotating fractional wheel
  fractions[-1]=r.uniform(.12,.95)
 elif mode==1: # one or more physically linked 9->0 rollovers
  run=int(r.integers(1,min(4,n-1)+1))
  digits[-run:]=[9]*run
  f=float(r.uniform(.45,.98));fractions[-1]=f
  for i in range(n-2,n-run-2,-1):
   if i>=0:fractions[i]=max(0.,min(.98,(f-.38)/.62*r.uniform(.75,1.15)))
 elif mode==2: # diverse partial digits, exact nominal phase for all wheel images
  for i in range(n): fractions[i]=r.uniform(.10,.92) if r.random()<.54 else r.uniform(0,.08)
 else: # mostly readable display, slight mechanical tolerance
  fractions[-1]=r.uniform(0,1);fractions[:-1]=r.uniform(0,.1,n-1)
 style=str(r.choice(FONT_SPLITS[split]));direction=1 if r.random()<.86 else -1
 labels=[]
 for j in range(n):
  x=start+j*pitch+r.uniform(-2,2);y=cy+r.uniform(-2,2)+(j-(n-1)/2)*r.uniform(-.45,.45)
  w=max(17,ww+int(r.integers(-2,3)));h=hh+int(r.integers(-4,5))
  b=int(np.clip(bg+r.uniform(-25,25),0,255));f=int(np.clip(fg+r.uniform(-22,22),0,255))
  # Last few colored drums preserve a different luminance and contrast.
  if j>=n-3 and r.random()<.6:b=int(np.clip(b+r.uniform(-50,25),0,255));f=int(np.clip(f+r.uniform(-12,10),0,255))
  cell=Image.new('L',(w*2,h*2),b)
  frac=float(fractions[j]);d=digits[j];step=h*r.uniform(.70,1.12)
  for k in (-1,0,1,2):
   relative=k-frac;theta=relative*math.pi/5
   if abs(theta)>1.35:continue
   dy=direction*step*math.sin(theta)/math.sin(math.pi/5)
   scale=max(.4,math.cos(theta))
   size=max(20,round(h*r.uniform(.73,.98)))*2
   ft=font(style,size)
   glyph=Image.new('L',(w*3,h*3),0);dr=ImageDraw.Draw(glyph)
   dr.text((glyph.width/2,glyph.height/2),str((d+k)%10),font=ft,fill=255,anchor='mm')
   bbox=glyph.getbbox()
   if not bbox:continue
   glyph=glyph.crop(bbox);glyph=glyph.resize((max(2,round(glyph.width*r.uniform(.87,1.07))),max(2,round(glyph.height*scale))),Image.Resampling.BICUBIC)
   # Keep partial digits on the cylindrical surface, naturally clipped by the window.
   cell.paste(f,(round(w-glyph.width/2),round(h+2*dy-glyph.height/2)),glyph)
  cell=cell.resize((w,h),Image.Resampling.LANCZOS)
  arr=np.asarray(cell,np.float32);yy=np.linspace(-1,1,h)[:,None]
  arr=arr*(1-r.uniform(.05,.42)*yy**2)+r.uniform(-5,5)
  if r.random()<.20: # minor motion ghost as the camera exposes during movement
   delta=int(r.choice([-2,-1,1,2]));arr=(1-r.uniform(.15,.32))*arr+r.uniform(.15,.32)*np.roll(arr,delta,axis=0)
  arr=np.asarray(np.clip(arr,0,255),np.uint8)
  cell=Image.fromarray(arr)
  if r.random()<.035:
   cell=Image.new('L',(w,h),b);digit=10;phase=100
  else:digit=d;phase=10*d+min(9,int(frac*10))
  canvas.paste(cell,(round(x-w/2),round(y-h/2)))
  labels.append((x,digit,phase))
 result=base.augment(canvas,r)
 if r.random()<.28:result=np.asarray(ImageOps.autocontrast(Image.fromarray(result),cutoff=1))
 if r.random()<.16:result=255-result
 return result,labels
def augment_real(r,pool):
 a,l=base.real_strip(r,pool)
 if r.random()<.38:a=np.asarray(ImageOps.autocontrast(Image.fromarray(a),cutoff=1))
 if r.random()<.22:a=255-a
 return a,l
def build(nc,ns,nr,split,seed,pool):
 rng=np.random.default_rng(seed);n=nc+ns+nr
 x=np.empty((n,1,H,W),np.uint8);o=np.zeros((n,G),np.float32);d=np.full((n,G),-100,np.int64);p=np.full((n,G),-100,np.int64);off=np.zeros((n,G),np.float32)
 rolled=0
 for i in range(n):
  if i<nc:a,labels=cylinder(rng,split)
  elif i<nc+ns:a,labels=base.synth(rng,split)
  else:a,labels=augment_real(rng,pool)
  x[i,0]=a;rolled+=sum(1 for _,_,phase in labels if phase!=100 and 2<=phase%10<=8)
  for c,digit,phase in labels:
   j=int(np.clip(math.floor(c/4),0,G-1))
   # Learn robust digit/phase evidence around a true center, but presence peak
   # remains at the annotated center itself. Neighbouring logits get soft targets.
   for ix in range(max(0,j-1),min(G,j+2)):
    v=1. if ix==j else .25
    if v>=o[i,ix]:
     o[i,ix]=v;d[i,ix]=digit;p[i,ix]=phase;off[i,ix]=c/4-ix-.5
 print('built',n,'strips with',rolled,'half/partial wheel phases',flush=True)
 if split=='train' and len(x)>=20 and OUT.is_dir():
  sheet=Image.new('L',(W*2,H*10),255)
  for k in range(20):sheet.paste(Image.fromarray(x[k,0]),((k%2)*W,(k//2)*H))
  sheet.save(OUT/'synthetic-rollover-examples.png')
 return tuple(torch.from_numpy(a) for a in (x,o,d,p,off))
def loss(out,ob,d,p,off):
 o,dl,pl,r=out;pos=ob>0
 obj=F.binary_cross_entropy_with_logits(o,ob,pos_weight=torch.tensor(5.,device=o.device))
 dc=F.cross_entropy(dl,d,ignore_index=-100,label_smoothing=.005)
 pc=F.cross_entropy(pl,p,ignore_index=-100,label_smoothing=.005)
 rc=(F.smooth_l1_loss(r[pos],off[pos],reduction='none')*ob[pos]).sum()/ob[pos].sum()
 return obj+dc+.42*pc+.35*rc
def evaluate(net,tensors,dev):
 net.eval();correct=wrong=reject=0;score=0;count=0
 with torch.inference_mode():
  for i in range(0,len(tensors[0]),64):
   x,o,d,p,r=[a[i:i+64].to(dev) for a in tensors]
   out=net(x.float()/255);score+=float(base.criterion(out,o,d,p,r));count+=1
   # Match local detector peak within one stride of each independently annotated center.
   probs=out[1].softmax(1);pres=out[0].sigmoid()
   peak=torch.stack([F.pad(pres[:,1:],(0,1)),pres,F.pad(pres[:,:-1],(1,0))],1).argmax(1)
   grid=torch.arange(G,device=dev)[None,:].expand_as(d);idx=(grid+(1-peak)).clamp(0,G-1)
   v=probs.gather(2,idx[:,None].expand(-1,11,-1));conf,pred=v.max(1);presence=pres.gather(1,idx)
   mask=(d!=-100)&(d!=10);valid=(presence>.35)&(conf>=.8)&(pred!=10)
   correct+=int((mask&valid&(pred==d)).sum());wrong+=int((mask&valid&(pred!=d)).sum());reject+=int((mask&~valid).sum())
 return {'loss':score/max(1,count),'correct':correct,'wrong':wrong,'rejected':reject,'threshold':.8}
def main():
 from inputs import verify_inputs, sha256, verify_v1
 verify_inputs()
 verify_v1(base.OUT)
 OUT.mkdir(parents=True, exist_ok=True)
 torch.manual_seed(17382);torch.set_num_threads(4)
 dev=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
 if dev.type=='cuda':torch.cuda.set_per_process_memory_fraction(.48);torch.backends.cudnn.benchmark=True
 print('device',dev,flush=True)
 b=wheel_data();g=collect();pool={k:[(v[0],v[1]) for v in b[k]+g[k]] for k in ('train','val','test')}
 # Validation/test use the identical first experiment sets and their original center labels.
 v=base.arrays(500,500,'cal',882002,pool['val']);test=base.arrays(700,700,'test',882003,pool['test']);unseen=base.arrays(0,500,'test',882004,[(q[0],q[1]) for q in g['gwf']])
 tr=build(15000,4000,6000,'train',882193,pool['train'])
 torch.save({'train_generated_strips':len(tr[0]),'seed':882193,'source_crops':len(pool['train'])},OUT/'training-data-summary.pt')
 net=base.StripReader().to(dev);net.load_state_dict(torch.load(ROOT/'artifacts/original-strip/strip-original.pth',weights_only=True,map_location=dev))
 baseline={k:evaluate(net,x,dev) for k,x in [('validation',v),('heldout',test),('unseen',unseen)]};print('baseline',baseline,flush=True)
 opt=torch.optim.AdamW(net.parameters(),lr=.00065,weight_decay=.0001);epochs=16;sched=torch.optim.lr_scheduler.CosineAnnealingLR(opt,epochs,eta_min=.00008)
 scaler=torch.amp.GradScaler('cuda',enabled=dev.type=='cuda')
 loader=torch.utils.data.DataLoader(torch.utils.data.TensorDataset(*tr),batch_size=48,shuffle=True,num_workers=0)
 best=1e9;history=[]
 for ep in range(1,epochs+1):
  net.train();t=time.perf_counter()
  for x,o,d,p,r in loader:
   x=x.to(dev,dtype=torch.float32)/255;o,d,p,r=[z.to(dev) for z in (o,d,p,r)];opt.zero_grad(set_to_none=True)
   with torch.autocast(device_type=dev.type,enabled=dev.type=='cuda'):l=loss(net(x),o,d,p,r)
   scaler.scale(l).backward();scaler.unscale_(opt);torch.nn.utils.clip_grad_norm_(net.parameters(),5);scaler.step(opt);scaler.update()
  sched.step();st=evaluate(net,v,dev);history.append(st);print(ep,st,'seconds',round(time.perf_counter()-t,1),flush=True)
  # Strictly choose validation; prioritize wrong accepts over missed readings.
  select=(4*st['wrong']+st['rejected'])/(st['correct']+st['wrong']+st['rejected'])+.1*st['loss']
  if select<best:
   best=select;torch.save({k:v.detach().cpu() for k,v in net.state_dict().items()},OUT/'strip-original.pth')
  (OUT/'history.json').write_text(json.dumps(history,indent=2))
 net.load_state_dict(torch.load(OUT/'strip-original.pth',weights_only=True,map_location=dev))
 final={k:evaluate(net,x,dev) for k,x in [('validation',v),('heldout',test),('unseen',unseen)]};print('FINAL',final,flush=True)
 net.cpu().eval();p=OUT/'strip-original.onnx';torch.onnx.export(net,torch.zeros((1,1,H,W)),str(p),input_names=['window'],output_names=['presence','digit','phase','center_offset'],dynamic_axes={k:{0:'batch'} for k in ['window','presence','digit','phase','center_offset']},opset_version=17,dynamo=False)
 import onnxruntime as ort
 opts=ort.SessionOptions();opts.intra_op_num_threads=2;sess=ort.InferenceSession(str(p),sess_options=opts,providers=['CPUExecutionProvider'])
 a=v[0][:1].numpy().astype(np.float32)/255;t=time.perf_counter();q=sess.run(None,{'window':a});ms=(time.perf_counter()-t)*1000
 with torch.inference_mode():ref=net(torch.from_numpy(a))
 assert all(np.allclose(x,y.numpy(),rtol=1e-4,atol=1e-4) for x,y in zip(q,ref))
 (OUT/'metrics.json').write_text(json.dumps({'baseline':baseline,'final':final,'generated_training_rows':len(tr[0]),'onnx_bytes':p.stat().st_size,'CPU_ms':ms,'source':'synthetic, licensed crops, own V1 only','checkpoint_sha256':sha256(OUT/'strip-original.pth'),'v1_checkpoint_sha256':sha256(base.OUT/'strip-original.pth'),'onnx_sha256':sha256(p)},indent=2))
 print('ONNX validated',p.stat().st_size,ms,flush=True)
if __name__=='__main__':main()
