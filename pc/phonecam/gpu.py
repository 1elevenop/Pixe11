"""The output chain on the GPU (OpenGL 3.3 through PySide6, no new dependency).

`GpuEffects.process` uploads the frame's two NV12 planes once, runs pass A (mirror/flip/rotate and
the baked colour table: lookups only, byte-exact with the CPU) and the look's optical effects (glow
blend, clarity, sharpening, vignette, grain, chroma push and aberration) as fragment shaders, and
reads the result back once: ~1.3 ms for colour alone, ~3.7 ms with a look at 1080p (the CPU takes
~9-15 ms). `apply` is the effects alone, for frames the CPU has already transformed and zoomed.

The CPU still prepares each frame's small inputs with LookProcessor.frame_params (1/8-size glow
maps, grain textures, random offsets), so both paths draw the same effect; the shaders reproduce
the CPU's integer maths (rounding, clipping, order) to within a few code values.

Threads: the offscreen surface must be made on the GUI thread (`prepare()` at start-up); each
worker thread then makes its own GL context with `GpuEffects()` and uses it only there.
Any GL problem raises GpuError and the caller falls back to the CPU path.
"""
from __future__ import annotations

import logging
import math
import os

import numpy as np

log = logging.getLogger("phonecam.gpu")

GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_UNPACK_ALIGNMENT, GL_PACK_ALIGNMENT = 0x0CF5, 0x0D05
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER = 0x2801, 0x2800
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T = 0x2802, 0x2803
GL_NEAREST, GL_LINEAR, GL_LINEAR_MIPMAP_NEAREST, GL_LINEAR_MIPMAP_LINEAR = 0x2600, 0x2601, 0x2701, 0x2703
GL_CLAMP_TO_EDGE = 0x812F
GL_UNSIGNED_BYTE, GL_FLOAT = 0x1401, 0x1406
GL_RED, GL_RG = 0x1903, 0x8227
GL_R8, GL_RG8, GL_R32F = 0x8229, 0x822B, 0x822E
GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_FRAMEBUFFER_COMPLETE = 0x8D40, 0x8CE0, 0x8CD5
GL_TRIANGLES = 0x0004
GL_VERSION, GL_RENDERER = 0x1F02, 0x1F01
GL_NO_ERROR = 0

_VERTEX = """#version 330 core
void main() {  // one triangle that covers the whole target
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""

# luma: screen-blend glow (+ light leak) -> clarity -> unsharp mask -> vignette -> grain,
# as looks.LookProcessor._effects
_LUMA = """#version 330 core
uniform sampler2D yTex, glowTex, noiseTex, weightTex;
uniform int useGlow, useNoise;
uniform float sharpenK, clarityK, vignette;
uniform ivec2 size, noiseOff;
out vec4 o;
float px(float v) { return floor(v * 255.0 + 0.5); }
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec2 uv = (vec2(p) + 0.5) / vec2(size);
    float acc = px(texelFetch(yTex, p, 0).r);
    if (useGlow == 1) acc += floor((255.0 - acc) * px(texture(glowTex, uv).r) / 256.0);
    if (clarityK != 0.0) {
        float a = acc / 255.0;
        float mid = floor(clamp(4.0 * a * (1.0 - a), 0.0, 1.0) * 256.0 + 0.5);
        acc += floor((acc - px(textureLod(yTex, uv, 3.0).r)) * clarityK * mid / 65536.0);
        acc = clamp(acc, 0.0, 255.0);
    }
    if (sharpenK > 0.0) {
        acc += clamp(floor((acc - px(textureLod(yTex, uv, 1.0).r)) * sharpenK / 256.0), -255.0, 255.0);
        acc = clamp(acc, 0.0, 255.0);
    }
    if (vignette != 0.0) {
        vec2 aspect = vec2(size) / float(max(size.x, size.y));
        float r = length((uv * 2.0 - 1.0) * aspect) / length(aspect);
        float t = clamp((r - 0.32) / 0.68, 0.0, 1.0);
        float gain = floor((1.0 - vignette * t * t * (3.0 - 2.0 * t)) * 256.0 + 0.5);
        acc = clamp(floor(acc * gain / 256.0), 0.0, 255.0);
    }
    if (useNoise == 1) {
        float w = texelFetch(weightTex, ivec2(int(acc), 0), 0).r;
        acc += floor((w * texelFetch(noiseTex, p + noiseOff, 0).r + 128.0) / 256.0);
    }
    o = vec4(clamp(acc, 0.0, 255.0) / 255.0, 0.0, 0.0, 1.0);
}
"""

# chroma: chromatic aberration (radial plane shift) -> glow/halation/leak colour push -> colour grain
_CHROMA = """#version 330 core
uniform sampler2D uvTex, puTex, pvTex, cnoiseTex;
uniform int usePu, usePv, useCn;
uniform float aberration;
uniform ivec2 size, offU, offV;
out vec4 o;
float px(float v) { return floor(v * 255.0 + 0.5); }
ivec2 scaled(ivec2 p, float s) {  // the same nearest sample as looks._aberration_maps
    vec2 half_ = vec2(size) / 2.0;
    vec2 q = floor((vec2(p) + 0.5 - half_) * s + half_ - 0.5 + 0.5);
    return ivec2(clamp(q, vec2(0.0), vec2(size) - 1.0));
}
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec2 uv = (vec2(p) + 0.5) / vec2(size);
    vec2 c;
    if (aberration != 0.0) {
        c = vec2(px(texelFetch(uvTex, scaled(p, 1.0 + aberration), 0).r),
                 px(texelFetch(uvTex, scaled(p, 1.0 - aberration), 0).g));
    } else {
        c = vec2(px(texelFetch(uvTex, p, 0).r), px(texelFetch(uvTex, p, 0).g));
    }
    if (usePu == 1) c.x += px(texture(puTex, uv).r) - 128.0;
    if (usePv == 1) c.y += px(texture(pvTex, uv).r) - 128.0;
    if (useCn == 1) {
        c.x += texelFetch(cnoiseTex, p + offU, 0).r;
        c.y += texelFetch(cnoiseTex, p + offV, 0).r;
    }
    o = vec4(clamp(c, 0.0, 255.0) / 255.0, 0.0, 1.0);
}
"""

# Pass A (step 4b): mirror/flip/rotate + the baked colour table (lut.NV12Tables), exactly as
# transform.nv12_transform followed by NV12Tables.apply: pure index maths and table lookups, so the
# result is the same bytes as the CPU. The tables are 64*64*256 entries laid out 1024x1024.
_PASS_A_COMMON = """
uniform ivec2 srcSize;   // the source luma size (before rotation)
uniform int mirror, flip, rot, useTable;
uniform sampler2D yTex, uvTex, lumaTab, chromaTab;
float px(float v) { return floor(v * 255.0 + 0.5); }
ivec2 srcAt(ivec2 p, ivec2 s) {  // output pixel -> source pixel of a plane of source size s
    ivec2 c = p;
    if (rot == 90) c = ivec2(p.y, s.y - 1 - p.x);
    else if (rot == 180) c = ivec2(s.x - 1 - p.x, s.y - 1 - p.y);
    else if (rot == 270) c = ivec2(s.x - 1 - p.y, p.x);
    if (flip == 1) c.y = s.y - 1 - c.y;
    if (mirror == 1) c.x = s.x - 1 - c.x;
    return c;
}
int lumaAt(ivec2 p) { return int(px(texelFetch(yTex, srcAt(p, srcSize), 0).r)); }
ivec2 pairAt(ivec2 q) {  // the U, V pair of output chroma sample q
    vec2 c = texelFetch(uvTex, srcAt(q, srcSize / 2), 0).rg;
    return ivec2(int(px(c.x)), int(px(c.y)));
}
ivec2 tabAt(ivec2 uv, int y) {
    int idx = ((((uv.x >> %(shift)d) << %(bits)d) | (uv.y >> %(shift)d)) << 8) | y;
    return ivec2(idx & 1023, idx >> 10);
}
"""
_PASS_A_LUMA = "#version 330 core\n" + _PASS_A_COMMON + """
out vec4 o;
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int y = lumaAt(p);
    float v = useTable == 1 ? texelFetch(lumaTab, tabAt(pairAt(p / 2), y), 0).r : float(y) / 255.0;
    o = vec4(v, 0.0, 0.0, 1.0);
}
"""
_PASS_A_CHROMA = "#version 330 core\n" + _PASS_A_COMMON + """
out vec4 o;
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy);
    ivec2 uv = pairAt(q);
    if (useTable == 1) {
        int y = (lumaAt(ivec2(2 * q.x, 2 * q.y)) + lumaAt(ivec2(2 * q.x, 2 * q.y + 1))) >> 1;  // as NV12Tables
        o = vec4(texelFetch(chromaTab, tabAt(uv, y), 0).rg, 0.0, 1.0);
    } else {
        o = vec4(vec2(uv) / 255.0, 0.0, 1.0);
    }
}
"""

# The fisheye lens (lens.py) as a variant of pass A: each output sample is the integer bilinear blend of
# four transformed source samples at the remap from lens.LensMap.texture (X*16, Y*16, alpha), exactly as
# LensMap.apply, then the colour table: the same bytes as the CPU's transform -> lens -> table.
_LENS_COMMON = """
uniform sampler2D lensY, lensUV;
uniform ivec2 outSize;  // the output luma size
int lensLuma(ivec2 p) {
    vec3 m = texelFetch(lensY, p, 0).rgb;
    int a = int(m.z);
    if (a == 0) return 16;
    int X = int(m.x), Y = int(m.y);
    int x0 = min(X >> 4, outSize.x - 2), y0 = min(Y >> 4, outSize.y - 2);
    int fx = X - x0 * 16, fy = Y - y0 * 16;
    int v = lumaAt(ivec2(x0, y0)) * (16 - fx) * (16 - fy) + lumaAt(ivec2(x0 + 1, y0)) * fx * (16 - fy)
          + lumaAt(ivec2(x0, y0 + 1)) * (16 - fx) * fy + lumaAt(ivec2(x0 + 1, y0 + 1)) * fx * fy;
    v = (v + 128) >> 8;
    if (a < 256) v = (v * a + 16 * (256 - a) + 128) >> 8;
    return v;
}
ivec2 lensPair(ivec2 q) {
    vec3 m = texelFetch(lensUV, q, 0).rgb;
    int a = int(m.z);
    if (a == 0) return ivec2(128);
    int X = int(m.x), Y = int(m.y);
    ivec2 cs = outSize / 2;
    int x0 = min(X >> 4, cs.x - 2), y0 = min(Y >> 4, cs.y - 2);
    int fx = X - x0 * 16, fy = Y - y0 * 16;
    ivec2 v = pairAt(ivec2(x0, y0)) * (16 - fx) * (16 - fy) + pairAt(ivec2(x0 + 1, y0)) * fx * (16 - fy)
            + pairAt(ivec2(x0, y0 + 1)) * (16 - fx) * fy + pairAt(ivec2(x0 + 1, y0 + 1)) * fx * fy;
    v = (v + 128) >> 8;
    if (a < 256) v = (v * a + 128 * (256 - a) + 128) >> 8;
    return v;
}
"""
_LENS_LUMA = "#version 330 core\n" + _PASS_A_COMMON + _LENS_COMMON + """
out vec4 o;
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int y = lensLuma(p);
    float v = useTable == 1 ? texelFetch(lumaTab, tabAt(lensPair(p / 2), y), 0).r : float(y) / 255.0;
    o = vec4(v, 0.0, 0.0, 1.0);
}
"""
_LENS_CHROMA = "#version 330 core\n" + _PASS_A_COMMON + _LENS_COMMON + """
out vec4 o;
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy);
    ivec2 uv = lensPair(q);
    if (useTable == 1) {
        int y = (lensLuma(ivec2(2 * q.x, 2 * q.y)) + lensLuma(ivec2(2 * q.x, 2 * q.y + 1))) >> 1;
        o = vec4(texelFetch(chromaTab, tabAt(uv, y), 0).rg, 0.0, 1.0);
    } else {
        o = vec4(vec2(uv) / 255.0, 0.0, 1.0);
    }
}
"""
GL_RGB, GL_RGB32F = 0x1907, 0x8815

# Depth (depth.py), its own pass after the whole chain: each sample's depth code is the small map sampled
# bilinearly at the sample's centre; the tables give a colour (Y, U, V) and a weight a (0..256) per code,
# blended as depth.apply: (v * (256 - a) + colour * a + 128) >> 8.
_DEPTH_COMMON = """#version 330 core
uniform sampler2D srcTex, depthTex, depthTab;
uniform ivec2 size;
out vec4 o;
float px(float v) { return floor(v * 255.0 + 0.5); }
vec4 tabAt(ivec2 p) {
    int d = int(px(texture(depthTex, (vec2(p) + 0.5) / vec2(size)).r));
    return texelFetch(depthTab, ivec2(d, 0), 0);
}
float mixed(float v, float c, float a) { return floor((v * (256.0 - a) + c * a + 128.0) / 256.0); }
"""
_DEPTH_LUMA = _DEPTH_COMMON + """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 t = tabAt(p);
    o = vec4(mixed(px(texelFetch(srcTex, p, 0).r), t.r, t.a) / 255.0, 0.0, 0.0, 1.0);
}
"""
# Background blur: the weight a from the same table, the "colour" the picture blurred: our own half-size
# levels (_HALF: the rounded mean of 2 x 2, edges repeated) and, per sample, levels k and k + 1 sampled
# bilinearly at the texel centre with 8-bit weights and mixed by the fraction, all in integers, as
# depth.blurred does it on the CPU.
_HALF = """#version 330 core
uniform sampler2D srcTex;
uniform ivec2 srcSize;
out vec4 o;
void main() {
    ivec2 p = 2 * ivec2(gl_FragCoord.xy);
    ivec2 q = min(p + 1, srcSize - 1);
    vec4 s = floor(texelFetch(srcTex, p, 0) * 255.0 + 0.5) + floor(texelFetch(srcTex, ivec2(q.x, p.y), 0) * 255.0 + 0.5)
           + floor(texelFetch(srcTex, ivec2(p.x, q.y), 0) * 255.0 + 0.5) + floor(texelFetch(srcTex, q, 0) * 255.0 + 0.5);
    o = floor((s + 2.0) / 4.0) / 255.0;
}
"""
_BLUR_COMMON = _DEPTH_COMMON + """
uniform sampler2D loTex, hiTex;
uniform ivec2 loSize, hiSize;
uniform int frac;
ivec3 taps(int i, int nOut, int nIn) {  // left tap, right tap, right weight 0..256 (as depth._axis)
    float pos = clamp((float(i) + 0.5) * float(nIn) / float(nOut) - 0.5, 0.0, float(nIn - 1));
    int i0 = int(floor(pos));
    return ivec3(i0, min(i0 + 1, nIn - 1), int(roundEven((pos - float(i0)) * 256.0)));
}
ivec2 at(sampler2D t, int x, int y) { vec2 v = texelFetch(t, ivec2(x, y), 0).rg; return ivec2(px(v.x), px(v.y)); }
ivec2 bilinear(sampler2D t, ivec2 p, ivec2 n) {  // x256
    ivec3 tx = taps(p.x, size.x, n.x), ty = taps(p.y, size.y, n.y);
    ivec2 r0 = at(t, tx.x, ty.x) * (256 - tx.z) + at(t, tx.y, ty.x) * tx.z;
    ivec2 r1 = at(t, tx.x, ty.y) * (256 - tx.z) + at(t, tx.y, ty.y) * tx.z;
    return (r0 * (256 - ty.z) + r1 * ty.z + 128) >> 8;
}
ivec2 blurAt(ivec2 p) {
    ivec2 v = bilinear(loTex, p, loSize);
    if (frac > 0) v = (v * (256 - frac) + bilinear(hiTex, p, hiSize) * frac + 128) >> 8;
    return (v + 128) >> 8;
}
"""
_BLUR_LUMA = _BLUR_COMMON + """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    o = vec4(mixed(px(texelFetch(srcTex, p, 0).r), float(blurAt(p).x), tabAt(p).a) / 255.0, 0.0, 0.0, 1.0);
}
"""
_BLUR_CHROMA = _BLUR_COMMON + """
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy);
    float a = tabAt(q).a;
    vec2 c = texelFetch(srcTex, q, 0).rg;
    ivec2 b = blurAt(q);
    o = vec4(mixed(px(c.x), float(b.x), a) / 255.0, mixed(px(c.y), float(b.y), a) / 255.0, 0.0, 1.0);
}
"""
_DEPTH_CHROMA = _DEPTH_COMMON + """
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy);
    vec4 t = tabAt(q);
    vec2 c = texelFetch(srcTex, q, 0).rg;
    o = vec4(mixed(px(c.x), t.g, t.a) / 255.0, mixed(px(c.y), t.b, t.a) / 255.0, 0.0, 1.0);
}
"""
GL_RGBA, GL_RGBA32F = 0x1908, 0x8814

# Overlays (overlay.py): up to 4 layers per draw onto a copy of the frame, bottom first, with the CPU blend's
# integer maths (overlay.blend): dst = (dst * (256 - a) + src * a + 128) >> 8, alpha 0..255 scaled to 0..256,
# chroma alpha the rounded mean of the four luma alphas. Each layer: (y, alpha) RG8 at its size and its
# (u, v) RG8 at half size; `rect` is its x, y, w, h in luma pixels (x, y even; it may reach past the edges).
_OVER_COMMON = """#version 330 core
uniform sampler2D dstTex, l0, l1, l2, l3, c0, c1, c2, c3;
uniform ivec4 rect0, rect1, rect2, rect3;
uniform int n;
out vec4 o;
float px(float v) { return floor(v * 255.0 + 0.5); }
vec4 lumaOf(int i, ivec2 q) {
    if (i == 0) return texelFetch(l0, q, 0);
    if (i == 1) return texelFetch(l1, q, 0);
    if (i == 2) return texelFetch(l2, q, 0);
    return texelFetch(l3, q, 0);
}
vec4 chromaOf(int i, ivec2 q) {
    if (i == 0) return texelFetch(c0, q, 0);
    if (i == 1) return texelFetch(c1, q, 0);
    if (i == 2) return texelFetch(c2, q, 0);
    return texelFetch(c3, q, 0);
}
ivec4 rectOf(int i) { return i == 0 ? rect0 : i == 1 ? rect1 : i == 2 ? rect2 : rect3; }
int alphaOf(int i, ivec2 q) { int a = int(px(lumaOf(i, q).g)); return a + (a >> 7); }
"""
_OVER_LUMA = _OVER_COMMON + """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int acc = int(px(texelFetch(dstTex, p, 0).r));
    for (int i = 0; i < 4; i++) {
        if (i >= n) break;
        ivec4 r = rectOf(i);
        ivec2 q = p - r.xy;
        if (q.x < 0 || q.y < 0 || q.x >= r.z || q.y >= r.w) continue;
        vec4 t = lumaOf(i, q);
        int a = int(px(t.g));
        a += a >> 7;
        acc = (acc * (256 - a) + int(px(t.r)) * a + 128) >> 8;
    }
    o = vec4(float(acc) / 255.0, 0.0, 0.0, 1.0);
}
"""
_OVER_CHROMA = _OVER_COMMON + """
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec2 d = texelFetch(dstTex, p, 0).rg;
    ivec2 acc = ivec2(int(px(d.x)), int(px(d.y)));
    for (int i = 0; i < 4; i++) {
        if (i >= n) break;
        ivec4 r = rectOf(i);
        ivec2 q = p - r.xy / 2;
        if (q.x < 0 || q.y < 0 || q.x >= r.z / 2 || q.y >= r.w / 2) continue;
        ivec2 l = 2 * q;
        int a = (alphaOf(i, l) + alphaOf(i, l + ivec2(0, 1)) + alphaOf(i, l + ivec2(1, 0))
                 + alphaOf(i, l + ivec2(1, 1)) + 2) >> 2;
        vec2 c = chromaOf(i, q).rg;
        acc = (acc * (256 - a) + ivec2(int(px(c.x)), int(px(c.y))) * a + 128) >> 8;
    }
    o = vec4(vec2(acc) / 255.0, 0.0, 1.0);
}
"""

_surface = None
_GL = None  # PySide6.QtOpenGL, imported by prepare() so a build without it fails there, quietly


class GpuError(RuntimeError):
    pass


def prepare() -> bool:
    """On the GUI thread, once: make the offscreen surface the worker threads draw on.
    False (and the CPU is used) when PIXE11_NO_GPU is set or OpenGL 3.3 is not available."""
    global _surface, _GL
    if os.environ.get("PIXE11_NO_GPU"):
        log.info("GPU off (PIXE11_NO_GPU)")
        return False
    try:
        from PySide6 import QtOpenGL
        from PySide6.QtGui import QOffscreenSurface, QOpenGLContext

        surface = QOffscreenSurface()
        surface.setFormat(_format())
        surface.create()
        if not surface.isValid():
            raise GpuError("no offscreen surface")
        probe = QOpenGLContext()  # can a 3.3 context actually draw here? (not on e.g. Qt's offscreen platform)
        probe.setFormat(_format())
        if not probe.create() or not probe.makeCurrent(surface):
            raise GpuError("no OpenGL context")
        fmt = probe.format()
        renderer = probe.functions().glGetString(GL_RENDERER)
        probe.doneCurrent()
        if (fmt.majorVersion(), fmt.minorVersion()) < (3, 3):
            raise GpuError(f"OpenGL {fmt.majorVersion()}.{fmt.minorVersion()} < 3.3")
        _surface, _GL = surface, QtOpenGL
        log.info("GPU ready: %s, OpenGL %d.%d", renderer, fmt.majorVersion(), fmt.minorVersion())
        return True
    except Exception as e:  # no GL driver, remote desktop, ...
        log.warning("GPU not available: %s", e)
        return False


_enabled = True  # the user's Hardware acceleration switch (set_enabled)


def ready() -> bool:
    """prepare() found a usable GPU (whatever the user's switch says)."""
    return _surface is not None


def set_enabled(on: bool) -> None:
    """The user's switch: off runs the look effects on the CPU from the next frame on."""
    global _enabled
    _enabled = bool(on)
    log.info("GPU %s by the user", "on" if _enabled else "off")


def available() -> bool:
    return _surface is not None and _enabled


def _format():
    from PySide6.QtGui import QSurfaceFormat

    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    return fmt


class GpuEffects:
    """A GL context and the two shader passes, owned by the thread that creates it."""

    def __init__(self) -> None:
        from PySide6.QtGui import QOpenGLContext

        if _surface is None or _GL is None:
            raise GpuError("gpu.prepare() was not called")
        QOpenGLShader, QOpenGLShaderProgram, QOpenGLVertexArrayObject = (
            _GL.QOpenGLShader, _GL.QOpenGLShaderProgram, _GL.QOpenGLVertexArrayObject)
        self._ctx = QOpenGLContext()
        self._ctx.setFormat(_format())
        if not self._ctx.create() or not self._ctx.makeCurrent(_surface):
            raise GpuError("could not create an OpenGL context")
        fmt = self._ctx.format()
        if (fmt.majorVersion(), fmt.minorVersion()) < (3, 3):
            raise GpuError(f"OpenGL {fmt.majorVersion()}.{fmt.minorVersion()} < 3.3")
        self.f = self._ctx.functions()
        self.renderer = f"{self.f.glGetString(GL_RENDERER)} ({self.f.glGetString(GL_VERSION)})"
        self._programs = {}
        from .lut import _CB, _CSHIFT  # the table's chroma quantisation, shared with the CPU path
        consts = {"shift": _CSHIFT, "bits": _CB}
        for name, src in (("luma", _LUMA), ("chroma", _CHROMA),
                          ("a_luma", _PASS_A_LUMA % consts), ("a_chroma", _PASS_A_CHROMA % consts),
                          ("l_luma", _LENS_LUMA % consts), ("l_chroma", _LENS_CHROMA % consts),
                          ("o_luma", _OVER_LUMA), ("o_chroma", _OVER_CHROMA)):
            prog = QOpenGLShaderProgram()
            if not (prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX)
                    and prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, src) and prog.link()):
                raise GpuError(f"shader {name}: {prog.log()}")
            self._programs[name] = prog
        self._vao = QOpenGLVertexArrayObject()
        self._vao.create()
        self._tex: dict[str, tuple[int, tuple]] = {}  # name -> (id, (w, h, internal format))
        self._uploaded: dict[str, int] = {}  # name -> id() of the static array last uploaded
        self._tables = None  # the NV12Tables now in the lumaTab/chromaTab textures (compared with `is`)
        self._lens = None  # the lens.LensMap now in the lensY/lensUV textures (compared with `is`)
        self._layers: dict[int, object] = {}  # overlay slot -> the overlay.Prepared now in its textures (`is`)
        self._fbo = self._gen(self.f.glGenFramebuffers)
        self.f.glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
        self.f.glPixelStorei(GL_PACK_ALIGNMENT, 1)
        self._check("init")
        log.info("GPU effects on %s", self.renderer)

    # -- GL helpers -----------------------------------------------------------------------

    @staticmethod
    def _gen(fn) -> int:
        ids = np.zeros(1, np.uintc)
        fn(1, ids)
        return int(ids[0])

    def _check(self, where: str) -> None:
        err = self.f.glGetError()
        if err != GL_NO_ERROR:
            raise GpuError(f"GL error 0x{err:04X} in {where}")

    def _texture(self, name: str, w: int, h: int, internal: int, fmt: int, typ: int, data: np.ndarray | None,
                 linear: bool = False, mipmaps: bool = False) -> int:
        """Create or update texture `name` (w x h) from `data` (None = storage only)."""
        f = self.f
        tid, shape = self._tex.get(name, (0, None))
        if not tid:
            tid = self._gen(f.glGenTextures)
        f.glBindTexture(GL_TEXTURE_2D, tid)
        if shape != (w, h, internal):
            if data is None:  # storage only; PySide6 takes no null pointer, so give it zeros once
                channels = 2 if fmt == GL_RG else 1
                data_or_zeros = np.zeros((h, w, channels), np.float32 if typ == GL_FLOAT else np.uint8)
            else:
                data_or_zeros = data
            f.glTexImage2D(GL_TEXTURE_2D, 0, internal, w, h, 0, fmt, typ, data_or_zeros)
            for k, v in ((GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE), (GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)):
                f.glTexParameteri(GL_TEXTURE_2D, k, v)
            self._tex[name] = (tid, (w, h, internal))
        elif data is not None:
            f.glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, w, h, fmt, typ, data)
        f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER,
                          GL_LINEAR_MIPMAP_NEAREST if mipmaps else (GL_LINEAR if linear else GL_NEAREST))
        f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR if linear else GL_NEAREST)
        if mipmaps:
            f.glGenerateMipmap(GL_TEXTURE_2D)
        return tid

    def _static(self, name: str, arr: np.ndarray) -> None:
        """Upload a rarely-changing int16 texture (grain) as float32, only when it is a new array."""
        if self._uploaded.get(name) == id(arr) and name in self._tex:
            return
        h, w = arr.shape
        self._texture(name, w, h, GL_R32F, GL_RED, GL_FLOAT, np.ascontiguousarray(arr, np.float32))
        self._uploaded[name] = id(arr)

    def _bind(self, prog, unit: int, uniform: str, tex: str) -> None:
        self.f.glActiveTexture(GL_TEXTURE0 + unit)
        self.f.glBindTexture(GL_TEXTURE_2D, self._tex[tex][0])
        self.f.glUniform1i(prog.uniformLocation(uniform), unit)

    def _draw(self, prog, target: str, w: int, h: int, fmt: int, out: np.ndarray | None) -> None:
        """Draw `prog` into texture `target`; read it back into `out` unless that is None."""
        f = self.f
        f.glBindFramebuffer(GL_FRAMEBUFFER, self._fbo)
        f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, self._tex[target][0], 0)
        if f.glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
            raise GpuError(f"framebuffer for {target} is incomplete")
        f.glViewport(0, 0, w, h)
        self._vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        if out is not None:
            f.glReadPixels(0, 0, w, h, fmt, GL_UNSIGNED_BYTE, out)
        self._vao.release()
        f.glBindFramebuffer(GL_FRAMEBUFFER, 0)

    def _read(self, target: str, w: int, h: int, fmt: int, out: np.ndarray) -> None:
        """Read texture `target` (already drawn) back into `out`."""
        f = self.f
        f.glBindFramebuffer(GL_FRAMEBUFFER, self._fbo)
        f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, self._tex[target][0], 0)
        f.glReadPixels(0, 0, w, h, fmt, GL_UNSIGNED_BYTE, out)
        f.glBindFramebuffer(GL_FRAMEBUFFER, 0)

    def make_current(self) -> None:
        if not self._ctx.makeCurrent(_surface):
            raise GpuError("could not make the OpenGL context current")

    def program(self, name: str, fragment: str):
        """A fragment shader (on the full-target triangle) compiled on first use, e.g. ascii_fx's."""
        prog = self._programs.get(name)
        if prog is None:
            prog = _GL.QOpenGLShaderProgram()
            if not (prog.addShaderFromSourceCode(_GL.QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX)
                    and prog.addShaderFromSourceCode(_GL.QOpenGLShader.ShaderTypeBit.Fragment, fragment)
                    and prog.link()):
                raise GpuError(f"shader {name}: {prog.log()}")
            self._programs[name] = prog
        return prog

    # -- the effects ----------------------------------------------------------------------

    def apply(self, proc, frame: np.ndarray, w: int, h: int) -> np.ndarray:
        """`proc`'s optical effects (looks.LookProcessor) on an NV12 frame; returns a new buffer."""
        return self.process(frame, w, h, proc=proc)[0]

    def process(self, frame: np.ndarray, w: int, h: int, mirror: bool = False, flip: bool = False,
                rotate: int = 0, tables=None, proc=None, lens=None, under=None,
                over=None) -> tuple[np.ndarray, int, int]:
        """The output chain on the GPU, one upload and one readback: mirror/flip/rotate (as
        transform.nv12_transform), the colour table `tables` (lut.NV12Tables, as its apply) and
        `proc`'s optical effects (looks.LookProcessor); `lens` (lens.LensMap for the output size) remaps
        between the transform and the table. Overlay layers ((x, y, overlay.Prepared) lists, bottom first,
        as OverlayStack.prepared gives them): `under` after the transform, before the lens and the table;
        `over` after the effects. Returns (new NV12 buffer, width, height)."""
        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w) or frame.dtype != np.uint8:
            raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
        if rotate not in (0, 90, 180, 270):
            raise ValueError(f"rotate must be 0, 90, 180 or 270, got {rotate}")
        if not self._ctx.makeCurrent(_surface):
            raise GpuError("could not make the OpenGL context current")
        frame = np.ascontiguousarray(frame)
        ow, oh = (h, w) if rotate % 180 else (w, h)
        if lens is not None and (lens.w, lens.h) != (ow, oh):
            raise ValueError(f"lens map is {lens.w}x{lens.h}, the output {ow}x{oh}")
        out = np.empty((oh * 3 // 2, ow), np.uint8)
        effects = proc is not None and proc.has_effects
        self._texture("y", w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, frame[:h], linear=True)
        self._texture("uv", w // 2, h // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, frame[h:])
        in_y, in_uv = "y", "uv"
        if under:
            self._pass_a(w, h, ow, oh, bool(mirror), bool(flip), rotate, None, None, dst=("t_y", "t_uv"))
            in_y, in_uv = self._overlay_pass(under, "t_y", "t_uv", ow, oh)
            if tables is not None or lens is not None:
                self._pass_a(ow, oh, ow, oh, False, False, 0, tables, lens, src=(in_y, in_uv))
                in_y, in_uv = "a_y", "a_uv"
        elif mirror or flip or rotate or tables is not None or lens is not None:
            self._pass_a(w, h, ow, oh, bool(mirror), bool(flip), rotate, tables, lens)
            in_y, in_uv = "a_y", "a_uv"
        elif not effects and not over:
            out[...] = frame
            return out, ow, oh
        if effects:
            y = None
            if proc.needs_luma:  # the glow maps are made on the CPU from the Y after colour
                if in_y == "y":
                    y = frame[:h]
                else:
                    self._read(in_y, ow, oh, GL_RED, out[:oh])
                    y = out[:oh]
            with proc._lock:  # same as the CPU path: one frame at a time per processor
                fx = proc.frame_params(y, ow, oh)
            self._effects(fx, in_y, in_uv, ow, oh, None if over else out)
            in_y, in_uv = "out_y", "out_uv"
        if over:
            in_y, in_uv = self._overlay_pass(over, in_y, in_uv, ow, oh)
        if over or not effects:
            self._read(in_y, ow, oh, GL_RED, out[:oh])
            self._read(in_uv, ow // 2, oh // 2, GL_RG, out[oh:])
        self._check("process")
        return out, ow, oh

    def _overlay_pass(self, layers, in_y: str, in_uv: str, w: int, h: int) -> tuple[str, str]:
        """Blend overlay layers (x, y, Prepared), bottom first, onto textures in_y / in_uv, 4 per draw;
        returns the textures holding the result."""
        f = self.f
        for k, (x, y, p) in enumerate(layers):  # upload a layer's frame only when it is a new one
            if self._layers.get(k) is not p:
                lh, lw = p.shape
                self._texture(f"ovl_y{k}", lw, lh, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, p.luma_rg())
                self._texture(f"ovl_uv{k}", lw // 2, lh // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE,
                              np.ascontiguousarray(p.uv))
                self._layers[k] = p
        for k in [k for k in self._layers if k >= len(layers)]:
            del self._layers[k]  # (its textures stay for reuse)
        flip = 0
        for start in range(0, len(layers), 4):
            group = layers[start:start + 4]
            outs = (f"ov{flip}_y", f"ov{flip}_uv")
            flip ^= 1
            self._texture(outs[0], w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, None, linear=True)
            self._texture(outs[1], w // 2, h // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, None)
            for name, src, target, tw, th in (("o_luma", in_y, outs[0], w, h),
                                              ("o_chroma", in_uv, outs[1], w // 2, h // 2)):
                prog = self._programs[name]
                prog.bind()
                self._bind(prog, 0, "dstTex", src)
                for i, (x, y, p) in enumerate(group):
                    k = start + i
                    self._bind(prog, 1 + i, f"l{i}", f"ovl_y{k}")
                    self._bind(prog, 5 + i, f"c{i}", f"ovl_uv{k}")
                    lh, lw = p.shape
                    f.glUniform4i(prog.uniformLocation(f"rect{i}"), x, y, lw, lh)
                for i in range(len(group), 4):  # unused samplers still need a valid texture
                    self._bind(prog, 1 + i, f"l{i}", f"ovl_y{start}")
                    self._bind(prog, 5 + i, f"c{i}", f"ovl_uv{start}")
                f.glUniform1i(prog.uniformLocation("n"), len(group))
                self._draw(prog, target, tw, th, 0, None)
                prog.release()
            in_y, in_uv = outs
        return in_y, in_uv

    def _pass_a(self, w: int, h: int, ow: int, oh: int, mirror: bool, flip: bool, rotate: int, tables,
                lens=None, src: tuple[str, str] = ("y", "uv"), dst: tuple[str, str] = ("a_y", "a_uv")) -> None:
        """Transform (+ lens) + colour table from the textures `src` into `dst` (no readback)."""
        f = self.f
        if tables is not None and tables is not self._tables:  # a new bake: upload once
            self._texture("lumaTab", 1024, 1024, GL_R8, GL_RED, GL_UNSIGNED_BYTE,
                          np.ascontiguousarray(tables.luma).reshape(1024, 1024))
            self._texture("chromaTab", 1024, 1024, GL_RG8, GL_RG, GL_UNSIGNED_BYTE,
                          np.ascontiguousarray(tables.chroma).view(np.uint8).reshape(1024, 1024, 2))
            self._tables = tables  # held, so a new table can't reuse its id() unnoticed
        if lens is not None and lens is not self._lens:  # a new lens map: upload once
            self._texture("lensY", ow, oh, GL_RGB32F, GL_RGB, GL_FLOAT, lens.texture("luma"))
            self._texture("lensUV", ow // 2, oh // 2, GL_RGB32F, GL_RGB, GL_FLOAT, lens.texture("chroma"))
            self._lens = lens
        self._texture(dst[0], ow, oh, GL_R8, GL_RED, GL_UNSIGNED_BYTE, None, linear=True)
        self._texture(dst[1], ow // 2, oh // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, None)
        pre = "a" if lens is None else "l"
        for name, target, tw, th in ((pre + "_luma", dst[0], ow, oh), (pre + "_chroma", dst[1], ow // 2, oh // 2)):
            prog = self._programs[name]
            prog.bind()
            self._bind(prog, 0, "yTex", src[0])
            self._bind(prog, 1, "uvTex", src[1])
            if tables is not None:
                self._bind(prog, 2, "lumaTab", "lumaTab")
                self._bind(prog, 3, "chromaTab", "chromaTab")
            f.glUniform2i(prog.uniformLocation("srcSize"), w, h)
            f.glUniform1i(prog.uniformLocation("mirror"), int(mirror))
            f.glUniform1i(prog.uniformLocation("flip"), int(flip))
            f.glUniform1i(prog.uniformLocation("rot"), rotate)
            f.glUniform1i(prog.uniformLocation("useTable"), int(tables is not None))
            if lens is not None:
                self._bind(prog, 4, "lensY", "lensY")
                self._bind(prog, 5, "lensUV", "lensUV")
                f.glUniform2i(prog.uniformLocation("outSize"), ow, oh)
            self._draw(prog, target, tw, th, 0, None)
            prog.release()

    def _effects(self, fx, in_y: str, in_uv: str, w: int, h: int, out: np.ndarray | None) -> None:
        """The look's optical effects (two passes) from textures in_y / in_uv into out_y / out_uv, read back
        into `out` unless that is None."""
        cw, ch = w // 2, h // 2
        f = self.f
        if fx.sharpen_k > 0 or fx.clarity_k != 0:  # blurred Y from the mipmap levels
            f.glBindTexture(GL_TEXTURE_2D, self._tex[in_y][0])
            f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR_MIPMAP_NEAREST)
            f.glGenerateMipmap(GL_TEXTURE_2D)
        self._texture("out_y", w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, None)
        self._texture("out_uv", cw, ch, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, None)
        for name, m in (("glow", fx.glow_y), ("pu", fx.push_u), ("pv", fx.push_v)):
            if m is not None:
                self._texture(name, m.shape[1], m.shape[0], GL_R8, GL_RED, GL_UNSIGNED_BYTE,
                              np.ascontiguousarray(m), linear=True)
        if fx.noise is not None:
            self._static("noise", fx.noise)
            self._static("weight", fx.grain_weight.reshape(1, 256))
        if fx.chroma_noise is not None:
            self._static("cnoise", fx.chroma_noise)
        ox, oy, cx, cy = fx.offsets

        prog = self._programs["luma"]
        prog.bind()
        self._bind(prog, 0, "yTex", in_y)
        f.glUniform1i(prog.uniformLocation("useGlow"), int(fx.glow_y is not None))
        f.glUniform1i(prog.uniformLocation("useNoise"), int(fx.noise is not None))
        if fx.glow_y is not None:
            self._bind(prog, 1, "glowTex", "glow")
        if fx.noise is not None:
            self._bind(prog, 2, "noiseTex", "noise")
            self._bind(prog, 3, "weightTex", "weight")
        f.glUniform1f(prog.uniformLocation("sharpenK"), float(fx.sharpen_k))
        f.glUniform1f(prog.uniformLocation("clarityK"), float(fx.clarity_k))
        f.glUniform1f(prog.uniformLocation("vignette"), float(fx.vignette))
        f.glUniform2i(prog.uniformLocation("size"), w, h)
        f.glUniform2i(prog.uniformLocation("noiseOff"), ox, oy)
        self._draw(prog, "out_y", w, h, GL_RED, None if out is None else out[:h])
        prog.release()

        prog = self._programs["chroma"]
        prog.bind()
        self._bind(prog, 0, "uvTex", in_uv)
        flags = {"usePu": fx.push_u is not None, "usePv": fx.push_v is not None, "useCn": fx.chroma_noise is not None}
        for k, on in flags.items():
            f.glUniform1i(prog.uniformLocation(k), int(on))
        if flags["usePu"]:
            self._bind(prog, 1, "puTex", "pu")
        if flags["usePv"]:
            self._bind(prog, 2, "pvTex", "pv")
        if flags["useCn"]:
            self._bind(prog, 3, "cnoiseTex", "cnoise")
        f.glUniform2i(prog.uniformLocation("size"), cw, ch)
        f.glUniform1f(prog.uniformLocation("aberration"), float(fx.aberration))
        f.glUniform2i(prog.uniformLocation("offU"), cx, cy)
        f.glUniform2i(prog.uniformLocation("offV"), (cx + 31) % 64, (cy + 17) % 64)
        self._draw(prog, "out_uv", cw, ch, GL_RG, None if out is None else out[h:])
        prog.release()

    def depth(self, frame: np.ndarray, w: int, h: int, dmap: np.ndarray, tables) -> np.ndarray:
        """The depth effect (depth.apply) on an NV12 frame with the u8 map `dmap` and depth.DepthTables
        `tables`: one upload, two passes, one readback. Returns a new buffer."""
        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w) or frame.dtype != np.uint8:
            raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
        if not self._ctx.makeCurrent(_surface):
            raise GpuError("could not make the OpenGL context current")
        progs = self.__dict__.setdefault("_depth_progs", {})
        if not progs:  # compiled on first use
            for name, src in (("luma", _DEPTH_LUMA), ("chroma", _DEPTH_CHROMA), ("b_luma", _BLUR_LUMA),
                              ("b_chroma", _BLUR_CHROMA), ("half", _HALF)):
                prog = _GL.QOpenGLShaderProgram()
                if not (prog.addShaderFromSourceCode(_GL.QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX)
                        and prog.addShaderFromSourceCode(_GL.QOpenGLShader.ShaderTypeBit.Fragment, src)
                        and prog.link()):
                    raise GpuError(f"shader depth_{name}: {prog.log()}")
                progs[name] = prog
        frame = np.ascontiguousarray(frame)
        self._texture("y", w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, frame[:h], linear=True)
        self._texture("uv", w // 2, h // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, frame[h:])
        seen = self.__dict__.get("_depth_seen", (None, None))  # (map, tables) now in the textures (`is`)
        if dmap is not seen[0]:
            mh, mw = dmap.shape
            self._texture("depth", mw, mh, GL_R8, GL_RED, GL_UNSIGNED_BYTE, np.ascontiguousarray(dmap, np.uint8),
                          linear=True)
        if tables is not seen[1]:
            self._texture("depthTab", 256, 1, GL_RGBA32F, GL_RGBA, GL_FLOAT, tables.texture())
        self._depth_seen = (dmap, tables)
        blur = tables.blur > 0
        levels: dict[str, list] = {}
        if blur:  # half-size levels of each plane up to floor(lod) + 1
            k = int(math.floor(tables.blur))
            half = progs["half"]
            for plane, (pw, ph, internal, fmt) in (("y", (w, h, GL_R8, GL_RED)),
                                                   ("uv", (w // 2, h // 2, GL_RG8, GL_RG))):
                chain = [(plane, pw, ph)]
                for lvl in range(1, k + 2):
                    src, sw, sh = chain[-1]
                    name, nw, nh = f"blur_{plane}{lvl}", max(1, sw // 2), max(1, sh // 2)
                    self._texture(name, nw, nh, internal, fmt, GL_UNSIGNED_BYTE, None)
                    half.bind()
                    self._bind(half, 0, "srcTex", src)
                    self.f.glUniform2i(half.uniformLocation("srcSize"), sw, sh)
                    self._draw(half, name, nw, nh, 0, None)
                    half.release()
                    chain.append((name, nw, nh))
                levels[plane] = chain
        self._texture("out_y", w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, None)
        self._texture("out_uv", w // 2, h // 2, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, None)
        out = np.empty((h * 3 // 2, w), np.uint8)
        for name, src, target, tw, th, fmt, dst in (("luma", "y", "out_y", w, h, GL_RED, out[:h]),
                                                    ("chroma", "uv", "out_uv", w // 2, h // 2, GL_RG, out[h:])):
            prog = progs[("b_" if blur else "") + name]
            prog.bind()
            self._bind(prog, 0, "srcTex", src)
            self._bind(prog, 1, "depthTex", "depth")
            self._bind(prog, 2, "depthTab", "depthTab")
            self.f.glUniform2i(prog.uniformLocation("size"), tw, th)
            if blur:
                chain = levels[src]
                k = int(math.floor(tables.blur))
                for unit, uniform, (tex, lw, lh) in ((3, "lo", chain[k]), (4, "hi", chain[k + 1])):
                    self._bind(prog, unit, uniform + "Tex", tex)
                    self.f.glUniform2i(prog.uniformLocation(uniform + "Size"), lw, lh)
                self.f.glUniform1i(prog.uniformLocation("frac"), int(round((tables.blur - k) * 256)))
            self._draw(prog, target, tw, th, fmt, dst)
            prog.release()
        self._check("depth")
        return out

    def close(self) -> None:
        """Free the GL objects with the context current, then release it (from the owning thread)."""
        try:
            if self._ctx.makeCurrent(_surface):
                f = self.f
                for tid, _shape in self._tex.values():
                    f.glDeleteTextures(1, np.array([tid], np.uintc))
                f.glDeleteFramebuffers(1, np.array([self._fbo], np.uintc))
                self._tex.clear()
                self._vao.destroy()
                self._programs.clear()
                self.__dict__.pop("_depth_progs", None)
                self._ctx.doneCurrent()
        except Exception:
            log.debug("GPU close", exc_info=True)
