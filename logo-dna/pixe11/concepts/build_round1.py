"""Round 1 concept sheet: writes the two concept SVGs and round1.html (render at 1600x1732)."""
import math
from pathlib import Path
HERE = Path(__file__).parent

def eye(cx, cy, r, ang):
    """Half disc under a slanted chord, wound against the body so it cuts a hole."""
    a = math.radians(ang); dx, dy = r*math.cos(a), r*math.sin(a)
    return f"M{cx+dx:.5f} {cy+dy:.5f}L{cx-dx:.5f} {cy-dy:.5f}A{r} {r} 0 0 0 {cx+dx:.5f} {cy+dy:.5f}Z"

def capsule(x, y, length, w, lean):
    """Upright bar, round top, from base centre (x, y), leaning right by `lean` degrees."""
    t = math.radians(lean); ux, uy = math.sin(t), -math.cos(t); nx, ny = math.cos(t), math.sin(t); h = w/2
    tx, ty = x+ux*length, y+uy*length
    p = lambda a, b: f"{a:.2f} {b:.2f}"
    return f"M{p(x-nx*h,y-ny*h)}L{p(tx-nx*h,ty-ny*h)}A{h} {h} 0 0 1 {p(tx+nx*h,ty+ny*h)}L{p(x+nx*h,y+ny*h)}Z"

W, GAP, LEAN = 36, 36*0.382, 8
step = (W+GAP)/math.cos(math.radians(LEAN))
EAR = (capsule(68, 120, 90, W, LEAN) + capsule(68+step, 120, 58, W, LEAN)
       + "M70 94L130 94A48 48 0 0 1 130 190L70 190A48 48 0 0 1 70 94Z"
       + eye(92, 136, 17, 24) + eye(143, 136, 17, -24))
PIX = ("M18 56A46 46 0 0 1 110 56L110 92A8 8 0 0 0 126 92L126 62.4A28.4 28.4 0 0 1 182.8 62.4"
       "L182.8 144A46 46 0 0 1 136.8 190L64 190A46 46 0 0 1 18 144Z"
       + eye(84, 134, 18, 24) + eye(141, 134, 18, -24))
MARKS = [("1", "Ear Eleven", "Ears = the 11 in Pixe11", EAR), ("2", "One Pixel", "One pixel, cut into the mascot", PIX)]
HUES = [("A", "Cobalt (app)", "#2057D4", "#ECEBE6"), ("B", "Ultramarine", "#3A2BD8", "#ECEBE6"), ("C", "Lime", "#D4FF1A", "#16180C")]

def svg(d, size, fill):
    return f'<svg viewBox="0 0 200 200" width="{size}" height="{size}"><path fill="{fill}" d="{d}"/></svg>'

cols = ""
for n, name, idea, d in MARKS:
    (HERE/f"round1-{n}.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><path d="{d}"/></svg>\n')
    tiles = "".join(f'<div><div class="tile" style="background:{h}">{svg(d,112,t)}</div><p>{k} &nbsp;{nm}</p></div>' for k, nm, h, t in HUES)
    sizes = lambda c: "".join(svg(d, z, c) for z in (16, 24, 32, 48))
    cols += f'''<section><h1><b>{n}</b>{name}<span>{idea}</span></h1>
<div class="scene"><canvas width="752" height="720"></canvas><div class="mid">{svg(d,210,"#ECEBE6")}<div class="wm">Pixe11</div></div></div>
<div class="lock">{svg(d,150,"#2057D4")}<span>Pixe11</span></div>
<div class="pair"><div class="big">{svg(d,170,"#000")}</div><div class="big k">{svg(d,170,"#fff")}</div></div>
<div class="tiles">{tiles}</div>
<div class="pair"><div class="sz">{sizes("#000")}</div><div class="sz k">{sizes("#fff")}</div></div></section>'''
(HERE/"round1.html").write_text(f'''<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="../fonts/fonts.css"><style>
*{{box-sizing:border-box;margin:0}}body{{width:1600px;height:1732px;background:#F5F4F0;font-family:Geist;color:#0C0D18;padding:32px;display:flex;gap:32px}}
section{{width:752px;display:flex;flex-direction:column;gap:20px}}h1{{font-size:34px;font-weight:500;display:flex;align-items:baseline;gap:16px;height:44px}}h1 b{{font-weight:500;color:#2057D4}}h1 span{{font-size:20px;font-weight:400;color:#666;margin-left:auto}}
.scene{{position:relative;height:720px;border-radius:24px;overflow:hidden}}.mid{{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:34px}}.wm{{font-size:56px;font-weight:500;letter-spacing:-.01em;color:#ECEBE6}}
.lock{{height:230px;background:#fff;border-radius:24px;display:flex;align-items:center;justify-content:center;gap:30px;font-size:118px;font-weight:500;letter-spacing:-.035em}}
.pair{{display:flex;gap:20px}}.pair>div{{flex:1;border-radius:24px;background:#fff;display:flex;align-items:center;justify-content:center}}.pair>.k{{background:#0C0D18}}.big{{height:240px}}.sz{{height:100px;gap:26px}}
.tiles{{display:flex;justify-content:space-between}}.tile{{width:200px;height:200px;border-radius:22%;display:flex;align-items:center;justify-content:center;margin:0 auto}}.tiles>div{{width:236px}}.tiles p{{text-align:center;font-size:20px;margin-top:10px}}
</style>{cols}<script>
const B=[0,32,8,40,2,34,10,42,48,16,56,24,50,18,58,26,12,44,4,36,14,46,6,38,60,28,52,20,62,30,54,22,3,35,11,43,1,33,9,41,51,19,59,27,49,17,57,25,15,47,7,39,13,45,5,37,63,31,55,23,61,29,53,21];
for(const c of document.querySelectorAll('canvas')){{const g=c.getContext('2d'),w=c.width,h=c.height;
const l=g.createLinearGradient(0,0,w*.35,h);l.addColorStop(0,'#07080E');l.addColorStop(.5,'#0C1536');l.addColorStop(1,'#2057D4');g.fillStyle=l;g.fillRect(0,0,w,h);
const s=6;for(let y=0;y<h/s;y++)for(let x=0;x<w/s;x++){{const u=x*s/w,v=y*s/h;
const crest=.80+.10*Math.sin(u*5.2+.6);let t=Math.max(0,(v-crest+.16)*2.2);t+=.45*Math.exp(-((u-1.02)**2+(v-.55)**2)/.045);
if(t>(B[(y%8)*8+x%8]+.5)/64){{g.fillStyle='rgba(205,220,255,'+Math.min(.85,.3+t*.5)+')';g.beginPath();g.arc(x*s+3,y*s+3,1.9,0,7);g.fill()}}}}}}
</script>''', encoding="utf-8")
