"""Final files for the Pixe11 mark: heroes H1 and H3, construction sheet, @2x board.
Run: python build_final.py   (importing build_draft rebuilds the draft files too)"""
import math
from build_draft import BOARD, BLACK, HERE, HUE, OFF, PIX, cuts, finish, px, render, svg

render("board-4x5@2x", *BOARD, scale=2)

script = BOARD[0][BOARD[0].index("<script>"):]
render("hero-h1-4x5", f'''<canvas width="1080" height="1350"></canvas><div class="m">{svg(230, OFF)}<b>Pixe11</b></div>''' + script, 1080, 1350,
       f"canvas{{position:absolute;inset:0}}.m{{position:absolute;inset:0 0 110px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:56px;color:{OFF}}}b{{font-size:74px;font-weight:500;letter-spacing:-.025em;line-height:1}}")

S = 8  # H3: 8 px per unit; the frame keeps the slot and both eyes, and cuts the left and bottom edges
render("hero-h3-4x5", f'''<svg width="1080" height="1350" viewBox="{54} {-6} {1080/S} {1350/S}" style="position:absolute;inset:0"><path fill="{OFF}" d="{PIX}"/></svg><p>Pixe11</p>''',
       1080, 1350, f"body{{background:{HUE};position:relative}}p{{position:absolute;right:64px;top:60px;font-size:44px;font-weight:500;letter-spacing:-.02em;color:{OFF}}}")

K, OX, OY = 6, 740-6*100.4, 120
X, Y = lambda u: round(OX+K*u, 1), lambda u: round(OY+K*u, 1)
o = []
line = lambda x1, y1, x2, y2, c="#333", extra="": o.append(f'<line x1="{X(x1)}" y1="{Y(y1)}" x2="{X(x2)}" y2="{Y(y2)}" stroke="{c}" {extra}/>')
def text(x, y, t, a="middle"): o.append(f'<text x="{X(x)}" y="{Y(y)}" text-anchor="{a}" dominant-baseline="middle">{t}</text>')
for i in range(-8, 7): line(110+16*i, -14, 110+16*i, 210, "#C4C4C4")          # grid: x = 16, set on the slot
for i in range(-6, 8): line(-20, 92+16*i, 220, 92+16*i, "#C4C4C4")
o.append(f'<path transform="translate({OX} {OY}) scale({K})" d="{PIX}" fill="#D6D6D6" stroke="{BLACK}" stroke-width="{1.5/K}"/>')
for cx, cy, r in ((64,56,46), (154.4,62.4,28.4), (118,92,8), (64,144,46), (136.8,144,46), (84,134,18), (141,134,18)):
    o.append(f'<circle cx="{X(cx)}" cy="{Y(cy)}" r="{K*r}" fill="none" stroke="#D63A3A"/><circle cx="{X(cx)}" cy="{Y(cy)}" r="3.5" fill="#D63A3A"/>')
for x, y in ((18,56),(110,56),(110,92),(126,92),(126,62.4),(182.8,62.4),(182.8,144),(136.8,190),(64,190),(18,144)):   # tangent points
    o.append(f'<rect x="{X(x)-4}" y="{Y(y)-4}" width="8" height="8" fill="#EDEDED" stroke="{BLACK}"/>')
def hdim(a, b, y, t):
    line(a, y, b, y)
    for u in (a, b): line(u, y-1.5, u, y+1.5)
    text((a+b)/2, y-4, t)
hdim(18, 110, 2, "92"); hdim(110, 126, 2, "x = 16"); hdim(126, 182.8, 2, "56.8"); hdim(18, 182.8, 202, "164.8")
line(209, 10, 209, 190); [line(207.5, v, 210.5, v) for v in (10, 190)]; text(211.5, 100, "180", "start")
line(64, 56, 10, 34); text(9, 34, "R 46 = 1", "end")
line(154.4, 62.4, 188, 49); text(189, 49, "R 28.4 = 0.618", "start")
line(118, 92, 188, 84); text(189, 84, "R 8 = x/2", "start")
line(136.8, 144, 188, 164); text(189, 164, "R 46 = 1", "start")
line(84, 134, 10, 134); text(9, 134, "R 18", "end")
t = math.radians(24)
for cx, sgn in ((84, -1), (141, 1)):
    line(cx, 134, cx+sgn*33, 134, extra='stroke-dasharray="5 4"'); line(cx, 134, cx+sgn*33*math.cos(t), 134-33*math.sin(t), extra='stroke-dasharray="5 4"')
    e = f"{X(cx+sgn*27*math.cos(t))} {Y(134-27*math.sin(t))}"
    o.append(f'<path d="M{X(cx+sgn*27)} {Y(134)}A{27*K} {27*K} 0 0 {1 if sgn<0 else 0} {e}" fill="none" stroke="#333"/>')
    text(cx+sgn*33, 126.5, "24°")
pair = lambda a, b: f"<div><small>{a}</small><strong>{b}</strong></div>"
render("construction-4x5", f'''<header>{pair("Brand","Pixe11")}{pair("Project","Logo DNA")}<em>P</em></header>
<main><svg width="1480" height="1640">{"".join(o)}</svg><div class="s"><div>{px}<p>One pixel</p></div><i>+</i><div>{cuts}<p>Three cuts</p></div><i>=</i><div>{svg(150, HUE)}<p>The mascot</p></div></div></main>
<footer>{pair("Mark","One Pixel, 3 shapes")}{pair("Unit","x = slot width")}<em>1/1 →</em></footer>''', 1600, 2000,
f'''body{{background:#EDEDED;color:{BLACK};padding:60px;display:flex;flex-direction:column;gap:20px}}header,footer,main{{border:1px solid #1A1A1A;border-radius:20px;overflow:hidden}}
header,footer{{height:100px;display:flex;align-items:center;padding-left:32px;gap:140px;flex:none}}small{{display:block;font-size:16px;color:#777}}strong{{font-size:24px;font-weight:500}}em{{margin-left:auto;width:200px;height:100%;background:{BLACK};color:#fff;font-style:normal;font-size:32px;display:grid;place-items:center}}
main{{flex:1;position:relative}}main>svg{{position:absolute;left:0;top:0}}text{{font-size:16px;fill:#333}}.s{{position:absolute;left:0;right:0;bottom:22px;display:flex;justify-content:center;align-items:center;gap:36px;text-align:center}}.s p{{font-size:16px;margin-top:4px}}.s i{{font-style:normal;font-size:32px}}''')

finish()
