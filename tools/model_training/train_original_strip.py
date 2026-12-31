"""Original full-window dense recognition experiment; no external model code/weights.
Only generated examples and previously verified licensed crop datasets used for training.
No private or third-party model inputs are accepted by this recipe.
"""
from pathlib import Path
import math,io,json,time,random,hashlib,sys
import numpy as np
from PIL import Image,ImageDraw,ImageFilter
import torch
from torch import nn
from torch.nn import functional as F
sys.path.insert(0,str(Path(__file__).resolve().parent))
from font_source import font,FONT_SPLITS
from licensed_crops import wheel_data,collect
ROOT=Path(__file__).parent
OUT=ROOT/'artifacts'/'original-strip'

W,H=384,96
G=W//4
def gray_background(r):
    inv=r.random()<.30
    bg=int(r.integers(30,95) if inv else r.integers(130,245))
    fg=int(r.integers(155,245) if inv else r.integers(8,80))
    return bg,fg
def synth(r,split):
    bg,fg=gray_background(r)
    back=int(np.clip(bg+r.uniform(-65,45),0,255))
    # Variable count, spacing, scale, vertical placement and mild perspective.
    n=int(r.choice([5,6,7,8,8,8,9]))
    pitch=float(r.uniform(W*.72/n,W*.92/n))
    width=pitch*float(r.uniform(.70,.97))
    cy=float(r.uniform(43,54));height=float(r.uniform(47,77))
    start=(W-(n-1)*pitch)/2+r.uniform(-10,10)
    arr=Image.new('L',(W,H),back)
    digits=[int(r.integers(0,10)) for _ in range(n)]
    # True reading and mechanically meaningful carry: low wheel rotates continuously;
    # upstream rolls start only near carry, with varied amount and physical layouts.
    phases=[d*10 for d in digits]; t=float(r.uniform(0,1))
    phases[-1]=digits[-1]*10+min(9,int(t*10))
    for j in range(n-2,-1,-1):
        if digits[j+1]==9 and phases[j+1]%10>=5 and r.random()<.78:phases[j]=digits[j]*10+int(r.uniform(2,9))
        else:phases[j]=digits[j]*10+int(r.random()<.20)
    # A range of transition examples; make half well-settled for ordinary reads.
    if r.random()<.33:phases=[d*10 for d in digits]
    if r.random()<.15:
        for j in range(n):phases[j]=digits[j]*10+int(r.integers(0,10))
    direction=1 if r.random()<.85 else -1
    style=str(r.choice(FONT_SPLITS[split]))
    label=[]
    for j in range(n):
        xx=start+j*pitch+r.uniform(-2,2);yy=cy+(j-(n-1)/2)*r.uniform(-.6,.6)+r.uniform(-1.5,1.5)
        wi=max(18,round(width+r.uniform(-2,2)));hh=max(32,round(height+r.uniform(-4,4)))
        b=int(np.clip(bg+r.uniform(-12,12),0,255));f=int(np.clip(fg+r.uniform(-18,18),0,255))
        if j>=n-3 and r.random()<.55: # dark-red channel reduction across lit red wheels
            b=int(np.clip(b+r.uniform(-25,20),0,255));f=int(np.clip(f+r.uniform(-20,5),0,255))
        cell=Image.new('L',(wi,hh),b); d=ImageDraw.Draw(cell)
        size=max(23,round(hh*r.uniform(.70,.99)))
        ft=font(style,size)
        step=hh*r.uniform(.77,1.16); digit=digits[j];phase=phases[j]
        for k in (-1,0,1,2):
            d.text((wi/2+r.uniform(-1,1),hh/2+direction*(k-(phase%10)/10)*step),str((digit+k)%10),font=ft,fill=f,anchor='mm')
        # Random poor visibility or obstruction becomes explicit unknown.
        if r.random()<.035:
            d.rectangle((0,0,wi,hh),fill=b);digit=10;phase=100
        elif r.random()<.10:
            shadow=int(np.clip(b*.55,0,255));d.rectangle((0,0,wi,int(hh*r.uniform(.05,.17))),fill=shadow)
        arr.paste(cell,(round(xx-wi/2),round(yy-hh/2)))
        label.append((xx,digit,phase))
    return augment(arr,r),label
def augment(im,r):
    a=np.asarray(im,np.float32)
    xx=np.linspace(-.5,.5,W)[None,:];yy=np.linspace(-.5,.5,H)[:,None]
    a=a*(1+xx*r.uniform(-.5,.5)+yy*r.uniform(-.45,.45))*r.uniform(.7,1.35)+r.uniform(-22,22)
    a+=r.normal(0,r.uniform(.5,6),a.shape)
    im=Image.fromarray(np.uint8(np.clip(a,0,255)))
    if r.random()<.5:im=im.filter(ImageFilter.GaussianBlur(float(r.uniform(.1,1.2))))
    return np.asarray(im,np.uint8)
def real_strip(r,pool):
    n=int(r.choice([6,7,8,8,8,9]))
    pitch=float(r.uniform(W*.72/n,W*.92/n));cx=(W-(n-1)*pitch)/2+r.uniform(-8,8)
    cy=float(r.uniform(43,54));h=int(r.integers(44,76));w=int(pitch*r.uniform(.76,1.02))
    bg=int(r.integers(40,195));im=Image.new('L',(W,H),bg)
    labels=[]
    for i in range(n):
        a,phase=pool[int(r.integers(0,len(pool)))]
        a=a[0];xx=cx+i*pitch+r.uniform(-1.5,1.5);yy=cy+r.uniform(-3,3)
        pic=Image.fromarray(a).resize((max(15,w+int(r.integers(-2,3))),h+int(r.integers(-4,5))),Image.Resampling.BILINEAR)
        im.paste(pic,(round(xx-pic.width/2),round(yy-pic.height/2)))
        # For real rolling phases, the exact mechanical whole digit is not
        # reliably defined in every crop. Supervise digit identity only close to
        # a settled display; the continuous phase still learns all examples.
        f=phase%10
        digit=10 if phase==100 else phase//10 if f<=1 else (phase//10+1)%10 if f>=9 else -100
        labels.append((xx,digit,phase))
    return augment(im,r),labels
def arrays(n_syn,n_real,split,seed,pool=None):
    rng=np.random.default_rng(seed)
    n=n_syn+n_real; x=np.empty((n,1,H,W),np.uint8)
    obj=np.zeros((n,G),np.float32);dig=np.full((n,G),-100,np.int64);phase=np.full((n,G),-100,np.int64);offset=np.zeros((n,G),np.float32)
    for i in range(n):
        img,labels=synth(rng,split) if i<n_syn else real_strip(rng,pool)
        x[i,0]=img
        for c,d,p in labels:
            pos=int(np.clip(math.floor(c/4),0,G-1))
            obj[i,pos]=1;dig[i,pos]=d;phase[i,pos]=p;offset[i,pos]=c/4-pos-.5
    print('generated',split,n,'strips',int(obj.sum()),'wheel centers',flush=True)
    return tuple(torch.from_numpy(a) for a in (x,obj,dig,phase,offset))
class ConvBlock(nn.Sequential):
    def __init__(self,a,b,stride=1):
        super().__init__(nn.Conv2d(a,b,3,stride=stride,padding=1,bias=False),nn.BatchNorm2d(b),nn.SiLU())
class StripReader(nn.Module):
    def __init__(self):
        super().__init__()
        self.vision=nn.Sequential(ConvBlock(1,16,2),ConvBlock(16,24,2),ConvBlock(24,32,(2,1)),ConvBlock(32,48),ConvBlock(48,64,(2,1)),ConvBlock(64,64))
        # Keep vertical spatial evidence and contextualize neighbouring wheels.
        self.reduce=nn.Sequential(nn.Conv1d(64*3,96,1),nn.BatchNorm1d(96),nn.SiLU(),nn.Conv1d(96,96,5,padding=2),nn.BatchNorm1d(96),nn.SiLU(),nn.Conv1d(96,96,5,padding=4,dilation=2),nn.SiLU())
        self.objectness=nn.Conv1d(96,1,1);self.digit=nn.Conv1d(96,11,1);self.phase=nn.Conv1d(96,101,1);self.offset=nn.Conv1d(96,1,1)
    def forward(self,x):
        z=self.vision(x)
        z=F.avg_pool2d(z,(2,1)).flatten(1,2)
        z=self.reduce(z)
        return self.objectness(z)[:,0],self.digit(z),self.phase(z),self.offset(z)[:,0]
def criterion(output,ob,d,p,off):
    o,dl,pl,r=output
    pos=ob>0
    ol=F.binary_cross_entropy_with_logits(o,ob,pos_weight=torch.tensor(5.,device=o.device))
    dc=F.cross_entropy(dl,d,ignore_index=-100,label_smoothing=.005)
    pc=F.cross_entropy(pl,p,ignore_index=-100,label_smoothing=.005)
    rc=F.smooth_l1_loss(r[pos],off[pos])
    return ol+dc+.42*pc+.35*rc
def evaluate(net,tensors,device):
    net.eval();correct=wrong=missing=0;loss=0;cnt=0
    with torch.inference_mode():
        for i in range(0,len(tensors[0]),64):
            x,o,d,p,r=[a[i:i+64].to(device) for a in tensors]
            x=x.float()/255
            out=net(x);loss+=float(criterion(out,o,d,p,r));cnt+=1
            q=out[0].sigmoid();dp=out[1].softmax(1); pred=dp.argmax(1); mask=(d!=-100)&(d!=10)
            valid=q>.5
            correct+=int(((pred==d)&mask&valid).sum());wrong+=int(((pred!=d)&mask&valid).sum());missing+=int((mask&~valid).sum())
    return {'loss':loss/max(1,cnt),'correct':correct,'wrong':wrong,'missed':missing}
def main():
    from inputs import verify_inputs, sha256
    verify_inputs()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/'v1-provenance.json').unlink(missing_ok=True)
    torch.manual_seed(918772);np.random.seed(123)
    torch.set_num_threads(4)
    dev=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    if dev.type=='cuda':torch.cuda.set_per_process_memory_fraction(.48);torch.backends.cudnn.benchmark=True
    print('device',dev,flush=True)
    b=wheel_data();g=collect()
    groups={s:[(v[0],v[1]) for v in b[s]+g[s]] for s in ('train','val','test')}
    print('licensed independent crop partitions', {k:len(v) for k,v in groups.items()},flush=True)
    tr=arrays(6500,3500,'train',882001,groups['train'])
    val=arrays(500,500,'cal',882002,groups['val'])
    test=arrays(700,700,'test',882003,groups['test'])
    unseen=arrays(0,500,'test',882004,[(v[0],v[1]) for v in g['gwf']])
    net=StripReader().to(dev);print('parameters',sum(p.numel() for p in net.parameters()),flush=True)
    opt=torch.optim.AdamW(net.parameters(),lr=.0015,weight_decay=.0001)
    epochs=10;sched=torch.optim.lr_scheduler.CosineAnnealingLR(opt,epochs,eta_min=.00012)
    scaler=torch.amp.GradScaler('cuda',enabled=dev.type=='cuda')
    dl=torch.utils.data.DataLoader(torch.utils.data.TensorDataset(*tr),batch_size=48,shuffle=True,num_workers=0)
    best=1e9;history=[]
    for ep in range(1,epochs+1):
        t=time.perf_counter();net.train()
        for x,o,d,p,r in dl:
            x=x.to(dev,dtype=torch.float32)/255;o,d,p,r=[a.to(dev) for a in (o,d,p,r)]
            opt.zero_grad(set_to_none=True)
            with torch.autocast(device_type=dev.type,enabled=dev.type=='cuda'):loss=criterion(net(x),o,d,p,r)
            scaler.scale(loss).backward();scaler.unscale_(opt);torch.nn.utils.clip_grad_norm_(net.parameters(),5);scaler.step(opt);scaler.update()
        sched.step(); st=evaluate(net,val,dev);history.append(st);print('epoch',ep,st,'seconds',round(time.perf_counter()-t,1),flush=True)
        if st['loss']<best:
            best=st['loss'];torch.save({k:v.detach().cpu() for k,v in net.state_dict().items()},OUT/'strip-original.pth')
        (OUT/'history.json').write_text(json.dumps(history,indent=2))
    net.load_state_dict(torch.load(OUT/'strip-original.pth',weights_only=True,map_location=dev))
    metrics={'validation':evaluate(net,val,dev),'heldout_composite':evaluate(net,test,dev),'unseen_GWF_composite':evaluate(net,unseen,dev),'parameters':sum(p.numel() for p in net.parameters()),'source':'original synthetic and previously verified licensed real crops; no external model code, weights or outputs'}
    print('FINAL',metrics,flush=True);net.cpu().eval()
    q=OUT/'strip-original.onnx';torch.onnx.export(net,torch.zeros((1,1,H,W)),str(q),input_names=['window'],output_names=['presence','digit','phase','center_offset'],dynamic_axes={k:{0:'batch'} for k in ['window','presence','digit','phase','center_offset']},opset_version=17,dynamo=False)
    import onnxruntime as ort
    ss=ort.SessionOptions();ss.intra_op_num_threads=2
    sess=ort.InferenceSession(str(q),sess_options=ss,providers=['CPUExecutionProvider'])
    a=test[0][:1].numpy().astype(np.float32)/255
    t=time.perf_counter();v=sess.run(None,{'window':a});metrics['CPU_ms']=1000*(time.perf_counter()-t);metrics['onnx_bytes']=q.stat().st_size
    with torch.inference_mode(): ref=net(torch.from_numpy(a))
    assert all(np.allclose(x,y.numpy(),rtol=1e-4,atol=1e-4) for x,y in zip(v,ref))
    (OUT/'metrics.json').write_text(json.dumps(metrics,indent=2));print('ONNX validated',metrics,flush=True)
    (OUT/'v1-provenance.json').write_text(json.dumps({'checkpoint_sha256':sha256(OUT/'strip-original.pth'),'recipe':'original-strip-v1'},indent=2))
if __name__=='__main__':main()
