"""Draft files for the Pixe11 mark (One Pixel, cobalt): masters, size test, app tiles, board.
Run: python build_draft.py   (needs Edge for the PNG renders)"""
import colorsys, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent/"concepts"))
from build_round1 import PIX, eye
HERE = Path(__file__).parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
HUE, WHITE, OFF = "#2057D4", "#FFFFFF", "#ECEBE6"
rgb = lambda h: tuple(int(h[i:i+2], 16) for i in (1, 3, 5))
def hls(l, s):
    h = colorsys.rgb_to_hls(*(v/255 for v in rgb(HUE)))[0]
    return "#%02X%02X%02X" % tuple(round(v*255) for v in colorsys.hls_to_rgb(h, l, s))
PALE, BLACK = hls(.94, .68), hls(.07, .33)
def cmyk(h):
    c = [1-v/255 for v in rgb(h)]; k = min(c)
    return tuple(round(100*(v-k)/(1-k)) if k < 1 else 0 for v in c) + (round(100*k),)
def lum(h):
    f = lambda v: v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4
    r, g, b = (f(v/255) for v in rgb(h)); return .2126*r+.7152*g+.0722*b
def contrast(a, b):
    x, y = sorted((lum(a), lum(b))); return (y+.05)/(x+.05)
SW = [("Cobalt", HUE), ("Near-black", BLACK), ("Pale tint", PALE), ("Off-white", OFF)]
for n, h in SW: print(n, h, rgb(h), cmyk(h))
print("contrast off-white/cobalt %.2f  off-white/near-black %.2f" % (contrast(OFF, HUE), contrast(OFF, BLACK)))

def svg(size, fill, d=PIX, extra=""):
    return f'<svg viewBox="0 0 200 200" width="{size}" height="{size}"><path fill="{fill}" d="{d}"/>{extra}</svg>'
POOL, JOBS = ThreadPoolExecutor(4), []
def shoot(page, w, h, scale, out):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:   # own profile, so renders can run side by side
        subprocess.run([EDGE, "--headless=new", "--hide-scrollbars", "--allow-file-access-from-files", "--virtual-time-budget=3000",
                        "--no-first-run", f"--user-data-dir={prof}", "--default-background-color=00000000", f"--window-size={w},{h}",
                        f"--force-device-scale-factor={scale}", f"--screenshot={out}", page.as_uri()], check=True, capture_output=True, timeout=60)
    page.unlink()
def render(name, body, w, h, css="", scale=1):
    html = f'<!doctype html><meta charset="utf-8"><title>Pixe11</title><link rel="stylesheet" href="fonts/fonts.css"><style>*{{box-sizing:border-box;margin:0}}body{{width:{w}px;height:{h}px;font-family:Geist;overflow:hidden}}{css}</style>{body}'
    if name == "board-4x5": (HERE/"board.html").write_text(html, encoding="utf-8")
    page = HERE/f"_{name}.html"; page.write_text(html, encoding="utf-8")
    JOBS.append(POOL.submit(shoot, page, w, h, scale, HERE/f"{name}.png"))
def finish():
    for j in JOBS: j.result()

for n, c in (("black", "#000"), ("white", "#fff")):
    (HERE/f"master-{n}.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><path fill="{c}" d="{PIX}"/></svg>\n')
cell = lambda c: "".join(f"<div>{svg(z, c)}<p>{z}</p></div>" for z in (16, 24, 32, 64))
render("size-test", f'<div class="r">{cell("#000")}</div><div class="r k">{cell("#fff")}</div>', 520, 280,
       ".r{height:140px;display:flex;gap:48px;align-items:center;justify-content:center;background:#fff}.r div{text-align:center}.r p{font-size:14px;margin-top:8px}.k{background:#000;color:#fff}")
for n, bg, fg in (("light", WHITE, HUE), ("dark", BLACK, WHITE), ("cobalt", HUE, WHITE)):
    render(f"app-tile-{n}", f'<div style="width:1024px;height:1024px;border-radius:225px;background:{bg};display:grid;place-items:center">{svg(620, fg)}</div>', 1024, 1024)

line = f'fill="none" stroke="{BLACK}" stroke-width="2.4"'
px = f'<svg viewBox="0 0 200 200" width="150" height="150"><rect x="18" y="10" width="164.8" height="180" rx="46" {line}/></svg>'
cuts = f'<svg viewBox="0 0 200 200" width="150" height="150"><path {line} d="M110 10L110 92A8 8 0 0 0 126 92L126 10{eye(84,134,18,24)}{eye(141,134,18,-24)}"/></svg>'
grid = "".join(f'<i style="background:{HUE}">{svg(34, WHITE)}</i>' if k == 5 else "<i></i>" for k in range(24))
sw = "".join(f'<div style="background:{h};color:{OFF if n in ("Cobalt","Near-black") else BLACK};flex:{2 if n=="Cobalt" else 1}"><b>{n}</b><span>{h}</span></div>' for n, h in SW)
BOARD = (f'''<main>
<div class="a"><canvas width="1440" height="792"></canvas><div class="mid">{svg(230, OFF)}<h1>Pixe11</h1><p>Your Android phone as a Windows webcam</p></div></div>
<div class="b">{svg(126, HUE)}<span>Pixe11</span></div>
<div class="c"><i style="background:{WHITE}">{svg(98, HUE)}</i><i style="background:{BLACK}">{svg(98, WHITE)}</i></div>
<div class="d"><div class="ph"><u></u><div class="g">{grid}</div></div></div>
<div class="e"><div>{px}<p>One pixel</p></div><s>+</s><div>{cuts}<p>Three cuts</p></div><s>=</s><div>{svg(150, HUE)}<p>The mascot</p></div></div>
<div class="f">{sw}</div></main>
<script>
const B=[0,32,8,40,2,34,10,42,48,16,56,24,50,18,58,26,12,44,4,36,14,46,6,38,60,28,52,20,62,30,54,22,3,35,11,43,1,33,9,41,51,19,59,27,49,17,57,25,15,47,7,39,13,45,5,37,63,31,55,23,61,29,53,21];
const c=document.querySelector('canvas'),g=c.getContext('2d'),w=c.width,h=c.height,k=devicePixelRatio;c.style.width=w+"px";c.style.height=h+"px";c.width=w*k;c.height=h*k;g.scale(k,k);
const l=g.createLinearGradient(w*.3,0,w*.62,h*1.05);
l.addColorStop(0,'{BLACK}');l.addColorStop(.5,'#0D1A42');l.addColorStop(1,'{HUE}');g.fillStyle=l;g.fillRect(0,0,w,h);
const s=6;for(let y=0;y<h/s;y++)for(let x=0;x<w/s;x++){{const u=x*s/w,v=y*s/h;
let t=Math.max(0,(v-(.90+.09*Math.sin(u*5+.5))+.13)*2.6)+.6*Math.exp(-((u-1.02)**2/.03+(v-.62)**2/.09));
if(t>(B[(y%8)*8+x%8]+.5)/64){{g.fillStyle='rgba(205,220,255,'+Math.min(.85,.3+t*.5)+')';g.beginPath();g.arc(x*s+3,y*s+3,1.9,0,7);g.fill()}}}}
</script>''', 1600, 2000, f'''
body{{background:#F5F4F0;color:{BLACK};padding:80px}}main{{display:grid;grid-template-columns:repeat(12,1fr);grid-template-rows:792px 480px 504px;column-gap:32px;row-gap:32px;width:1440px}}
main>div{{border-radius:24px;overflow:hidden;position:relative;background:#fff;display:flex;align-items:center;justify-content:center;min-width:0}}
.a{{grid-column:1/13}}.a canvas{{position:absolute;inset:0}}.mid{{position:relative;text-align:center;color:{OFF}}}.mid h1{{font-size:84px;font-weight:500;letter-spacing:-.025em;margin-top:26px;line-height:1.1}}.mid p{{font-size:26px;margin-top:14px}}
.b{{grid-column:1/5;gap:20px;font-size:84px;font-weight:500;letter-spacing:-.035em}}
main>.c{{grid-column:5/9;background:{PALE};gap:28px}}.c i{{width:164px;height:164px;border-radius:22%;display:grid;place-items:center}}
main>.d{{grid-column:9/13;background:{HUE};align-items:flex-start}}.ph{{margin-top:56px;width:286px;height:560px;border-radius:44px 44px 0 0;background:{BLACK};padding:10px}}.ph u{{display:block;position:absolute;left:50%;top:80px;width:12px;height:12px;margin-left:-6px;border-radius:50%;background:{BLACK};z-index:1}}
.g{{height:100%;border-radius:34px 34px 0 0;background:{PALE};padding:54px 20px;display:grid;grid-template-columns:repeat(4,46px);grid-auto-rows:46px;gap:24px 14px;justify-content:center}}.g i{{border-radius:22%;background:#fff;display:grid;place-items:center}}
.e{{grid-column:1/7;gap:22px;text-align:center}}.e p{{font-size:20px;margin-top:22px}}.e s{{text-decoration:none;font-size:36px;margin-bottom:44px}}
main>.f{{grid-column:7/13;align-items:stretch}}.f div{{padding:24px 18px;display:flex;flex-direction:column;justify-content:flex-end;gap:4px;font-size:18px}}.f b{{font-weight:500}}''')
render("board-4x5", *BOARD)
if __name__ == "__main__": finish()
