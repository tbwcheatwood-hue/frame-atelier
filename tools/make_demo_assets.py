#!/usr/bin/env python3
"""Render the authored Stormglass Station demo plates; no external assets."""
import math
import random
from pathlib import Path

try:
    import numpy as np
except ImportError as exc:  # pragma: no cover - developer tool only
    raise SystemExit(
        "tools/make_demo_assets.py needs numpy: python3 -m pip install numpy") from exc

from PIL import Image,ImageDraw,ImageFilter

W,H=1600,900
ROOT=Path(__file__).resolve().parent.parent/'assets'
ROOT.mkdir(parents=True,exist_ok=True)
r=random.Random(816424)
X,Y=np.meshgrid(np.arange(W),np.arange(H))
def blank(): return Image.new('RGBA',(W,H))
def blur(i,amount):return i.filter(ImageFilter.GaussianBlur(amount))
def haze(cx,cy,sx,sy):return np.exp(-((X-cx)/sx)**2 - ((Y-cy)/sy)**2)
def save(i,n):i.save(ROOT/(n+'.png'),optimize=True)
def glow(b,paint,radius):
 o=blank();paint(ImageDraw.Draw(o));return Image.alpha_composite(Image.alpha_composite(b,blur(o,radius)),o)
light=haze(1150,470,670,350)*.70+haze(510,490,480,170)*.34+haze(1150,730,700,190)*.27
shade=np.clip(((Y-575)/345),0,1)
pix=np.stack([8+23*light-4*shade,22+89*light-12*shade,33+111*light-9*shade],2)
noise=np.random.default_rng(419).normal(0,.94,(H,W,1))
city=Image.fromarray(np.uint8(np.clip(pix+noise,0,255)),'RGB').convert('RGBA')
d=ImageDraw.Draw(city)
# Distant flooded skyline and roof silhouettes.
for layer,(baseline,c,hh) in enumerate([(567,(20,48,60),150),(596,(13,37,49),210),(657,(9,29,39),172)]):
 x=-60
 while x<W:
  width=r.randint(20,85); top=baseline-r.randint(28,hh)
  d.rectangle((x,top,x+width,baseline),fill=c)
  inset=r.randint(5,12); attic=r.randrange(6,27)
  d.rectangle((x+inset,top-attic,x+width-inset,top),fill=c)
  d.line((x+1,top,x+width-1,top),fill=tuple(k+9 for k in c))
  if width>45 and r.random()<.6: d.line((x+width//2,top-attic,x+width//2,top-attic-r.randrange(9,33)),fill=c,width=2)
  for yy in range(top+16,baseline-5,11):
   for xx in range(x+6,x+width-4,9):
    if r.random() < .24:
     col=r.choice([(61,101,110),(78,121,125),(43,77,85),(102,106,89),(138,117,83)])
     d.rectangle((xx,yy,xx+r.choice([2,3,4]),yy+2),fill=col)
  x+=width+r.randint(6,28)
# Far right monolithic terminal tower.
for rect in ((1198,313,1324,662),(1220,244,1304,431),(1247,215,1277,322)):
 d.rectangle(rect,fill=(10,28,39),outline=(36,64,74),width=2)
d.line((1264,186,1264,215),fill=(57,98,101),width=2)
for y in range(264,638,13):
 for x in (1235,1246,1269,1281,1292):
  if r.random()<.64 and (y<314 or r.random()<.28): d.rounded_rectangle((x,y,x+2,y+4),radius=1,fill=r.choice([(95,139,139),(159,149,115),(151,84,115)]))
# Street lights and reflected light scatter.
ref=blank(); rd=ImageDraw.Draw(ref)
for i in range(4800):
 y=r.randint(657,H-1); x=r.randrange(W)
 building=max(0,1-abs(x-1080)/670)*.7 + max(0,1-abs(x-440)/280)*.3
 if r.random()>building: continue
 b=r.randint(11,80);dx=r.randint(1,18)+int((y-657)/30)
 rd.line((x,y,x+dx,y),fill=r.choice([(22,106,132,b),(208,125,63,b),(134,56,104,b),(41,94,116,b)]),width=1)
city=Image.alpha_composite(city,blur(ref,3))
city=Image.alpha_composite(city,ref)
def lights(p):
 for x,y,col in [(926,533,(73,207,223,210)),(1093,507,(97,208,211,210)),(1287,478,(245,92,147,200)),(1406,526,(70,188,211,220)),(1532,518,(202,97,136,215)),(194,522,(245,174,100,170))]:
  p.rounded_rectangle((x,y,x+4,y+27),radius=2,fill=col)
  for k in range(13):
   q=y+144+k*10
   p.line((x-r.randint(1,17),q,x+r.randint(1,17),q),fill=(*col[:3],max(12,185-k*11)),width=1)
city=glow(city,lights,12)
fog=Image.new('RGBA',(W,H),(109,170,176))
fog.putalpha(Image.fromarray(np.uint8(np.clip(44*haze(1167,436,843,113)+27*haze(400,511,480,95),0,255)),'L'))
city=Image.alpha_composite(city,fog)
search=blank(); Draw=ImageDraw.Draw(search);Draw.polygon([(1434,461),(1009,368),(1034,443)],fill=(210,182,143,44))
city=Image.alpha_composite(city,blur(search,15))
save(city,'city')

train=blank();d=ImageDraw.Draw(train)
# Perspective viaduct: the far end converges above the horizon.
d.polygon([(25,697),(1408,554),(1315,571),(0,726)],fill=(24,34,39,255))
d.polygon([(0,702),(1408,554),(1388,581),(0,750)],fill=(12,25,33,255))
d.line([(0,706),(1416,555)],fill=(84,111,116),width=3)
d.line([(0,719),(1416,565)],fill=(153,119,78),width=2)
for i in range(27):
 x=25+i*53;y=int(719-x*.109)
 d.line((x,y-8,x-26,y+5),fill=(63,77,70),width=2)
for x in [55,243,421,590,764,935,1090,1210]:
 y=int(742-x*.118)
 d.polygon([(x,y),(x+27,y-2),(x+40,y+122),(x-19,y+122)],fill=(10,24,30,255))
 d.polygon([(x,y),(x+5,y),(x-3,y+115),(x-19,y+122)],fill=(38,64,71,255))
 d.line((x+15,y+11,x+23,y+100),fill=(34,57,66),width=2)
# Train shell with metallic faces; coherent single vanishing direction.
d.polygon([(315,548),(742,504),(1244,505),(1236,560),(334,668),(301,657),(286,632),(286,580)],fill=(11,20,25),outline=(11,17,24),width=6)
d.polygon([(304,555),(742,510),(1244,509),(1233,526),(327,593),(290,583)],fill=(81,110,116))
d.polygon([(327,593),(1233,526),(1230,550),(337,650),(299,638)],fill=(43,66,77))
d.polygon([(288,580),(325,593),(337,650),(311,649),(286,629)],fill=(66,88,98))
d.line([(318,564),(724,525),(1236,513)],fill=(144,175,175),width=2)
d.line([(337,640),(1231,547)],fill=(106,88,67),width=3)
d.line([(333,657),(1231,552)],fill=(40,52,59),width=4)
windows=[]
for i in range(23):
 x=int(349+50*i-0.72*i*i); y=int(600-(x-350)*.079); w=int(33-0.94*i); h=int(24-i*.57)
 if i in (5,12,18): d.line((x,y-9,x+3,y+h+11),fill=(22,34,42),width=2);continue
 d.polygon([(x-2,y-3),(x+w+3,y-4),(x+w+4,y+h),(x-1,y+h+2)],fill=(20,32,37))
 windows.append((x,y,w,h))
d.polygon([(293,588),(313,595),(322,614),(291,608)],fill=(16,33,44))
d.line([(294,590),(311,596),(317,608)],fill=(94,142,150),width=2)
def bulbs(q):
 for x,y,w,h in windows:
  q.polygon([(x,y),(x+w,y-1),(x+w+1,y+h-2),(x+1,y+h)],fill=(218,150,81,255))
  q.line((x+2,y+2,x+w-1,y+1),fill=(255,219,151,255),width=2)
  q.line((x+w//2,y+1,x+w//2+1,y+h-1),fill=(80,62,53,255),width=2)
 for x,y,z in [(293,623,7),(318,631,8)]:
  q.ellipse((x-z,y-z,x+z,y+z),fill=(255,194,122,255));q.ellipse((x-z+2,y-z+2,x+z-2,y+z-2),fill=(255,242,188,255))
train=glow(train,bulbs,14)
save(train,'train')

truss=blank();d=ImageDraw.Draw(truss)
def beam(a,b,w):
 x,y=a;xx,yy=b; length=math.hypot(xx-x,yy-y);u=(xx-x)/length;v=(yy-y)/length
 def pt(t,k):return (x+t*u-k*v,y+t*v+k*u)
 def strip(i,j,color):d.polygon((pt(0,i),pt(length,i),pt(length,j),pt(0,j)),fill=color)
 strip(-w/2,w/2,(11,22,28,255));strip(-w*.50,-w*.37,(55,81,87,255));strip(-w*.37,-w*.18,(31,50,55,255));strip(w*.33,w*.44,(27,40,42,255))
 for j in range(230):
  l=r.random()*length;s=r.uniform(-w*.33,w*.43);k=r.randint(1,17); tint=r.choice([(47,56,55),(46,38,33),(22,30,31),(65,55,45),(27,48,53)])
  d.line((pt(l,s),pt(min(length,l+k),s)),fill=tint,width=r.choice((1,1,2)))
 for l in range(17,int(length),27):
  for s in (-w*.32,w*.30):
   x0,y0=pt(l,s);rad=3 if w>40 else 2
   d.ellipse((x0-rad,y0-rad,x0+rad,y0+rad),fill=(9,16,20),outline=(70,75,70),width=1)
   d.point((int(x0-1),int(y0-1)),fill=(152,129,95))
beam((-170,103),(1625,59),76);beam((-100,835),(1700,931),76)
beam((228,-105),(45,719),139)
beam((564,-130),(58,899),111)
beam((647,-105),(1209,944),122)
beam((1456,-96),(1036,700),43)
beam((1645,105),(1422,960),85)
beam((-103,209),(1598,110),30)
# Warm practical fixture to the left, attached to the beam.
d.line((158,45,162,205),fill=(11,20,23),width=7)
d.ellipse((105,173,211,202),fill=(26,32,30),outline=(84,67,41),width=3)
def lantern(p):
 p.ellipse((114,186,203,210),fill=(255,170,63,246),outline=(255,186,75),width=3)
 p.ellipse((124,194,193,208),fill=(255,227,145,255))
truss=glow(truss,lantern,20)
save(truss,'truss')

rain=blank();d=ImageDraw.Draw(rain)
for i in range(1300):
 x=r.randrange(W);y=r.randrange(H);l=r.randrange(2,32);a=r.randrange(13,92)
 d.line((x,y,x-2,y+l),fill=(135,195,205,a),width=r.choice((1,1,1,2)))
 if i%14==0: d.ellipse((x-2,y+l-1,x+1,y+l+2),fill=(209,229,228,a+9))
for i in range(260):
 x=r.randrange(W);y=r.randrange(H); rr=r.uniform(1.2,3.5); aa=r.randrange(14,53)
 d.ellipse((x-rr,y-rr,x+rr,y+rr),outline=(154,212,216,aa),width=1)
save(rain,'rain')
