"""The look's per-pixel optical effects on the GPU (OpenGL 3.3 through PySide6, no new dependency).

On the CPU (looks.LookProcessor) the glow blend, sharpening, vignette, grain and chroma push cost
~11-15 ms per 1080p frame. Here the frame's two NV12 planes are uploaded, both passes run as
fragment shaders and the planes are read back: ~2-3 ms, most of it the upload and readback.

The CPU still prepares each frame's small inputs with LookProcessor.frame_params (1/8-size glow
maps, grain textures, random offsets), so both paths draw the same effect; the shaders reproduce
the CPU's integer maths (rounding, clipping, order) to within a few code values.

Threads: the offscreen surface must be made on the GUI thread (`prepare()` at start-up); each
worker thread then makes its own GL context with `GpuEffects()` and uses it only there.
Any GL problem raises GpuError and the caller falls back to the CPU path.
"""
from __future__ import annotations

import logging
import os

import numpy as np

log = logging.getLogger("phonecam.gpu")

GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_UNPACK_ALIGNMENT, GL_PACK_ALIGNMENT = 0x0CF5, 0x0D05
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER = 0x2801, 0x2800
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T = 0x2802, 0x2803
GL_NEAREST, GL_LINEAR, GL_LINEAR_MIPMAP_NEAREST = 0x2600, 0x2601, 0x2701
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

_surface = None
_GL = None  # PySide6.QtOpenGL, imported by prepare() so a build without it fails there, quietly


class GpuError(RuntimeError):
    pass


def prepare() -> bool:
    """On the GUI thread, once: make the offscreen surface the worker threads draw on.
    False (and the CPU is used) when EYEX1_NO_GPU is set or OpenGL 3.3 is not available."""
    global _surface, _GL
    if os.environ.get("EYEX1_NO_GPU"):
        log.info("GPU off (EYEX1_NO_GPU)")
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
        for name, src in (("luma", _LUMA), ("chroma", _CHROMA)):
            prog = QOpenGLShaderProgram()
            if not (prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX)
                    and prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, src) and prog.link()):
                raise GpuError(f"shader {name}: {prog.log()}")
            self._programs[name] = prog
        self._vao = QOpenGLVertexArrayObject()
        self._vao.create()
        self._tex: dict[str, tuple[int, tuple]] = {}  # name -> (id, (w, h, internal format))
        self._uploaded: dict[str, int] = {}  # name -> id() of the static array last uploaded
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

    def _draw(self, prog, target: str, w: int, h: int, fmt: int, out: np.ndarray) -> None:
        f = self.f
        f.glBindFramebuffer(GL_FRAMEBUFFER, self._fbo)
        f.glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, self._tex[target][0], 0)
        if f.glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
            raise GpuError(f"framebuffer for {target} is incomplete")
        f.glViewport(0, 0, w, h)
        self._vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)
        f.glReadPixels(0, 0, w, h, fmt, GL_UNSIGNED_BYTE, out)
        self._vao.release()
        f.glBindFramebuffer(GL_FRAMEBUFFER, 0)

    # -- the effects ----------------------------------------------------------------------

    def apply(self, proc, frame: np.ndarray, w: int, h: int) -> np.ndarray:
        """`proc`'s optical effects (looks.LookProcessor) on an NV12 frame; returns a new buffer."""
        if w % 2 or h % 2 or frame.shape != (h * 3 // 2, w) or frame.dtype != np.uint8:
            raise ValueError(f"expected a uint8 NV12 buffer of shape {(h * 3 // 2, w)}, got {frame.shape}")
        if not self._ctx.makeCurrent(_surface):
            raise GpuError("could not make the OpenGL context current")
        frame = np.ascontiguousarray(frame)
        y, uv = frame[:h], frame[h:]
        with proc._lock:  # same as the CPU path: one frame at a time per processor
            fx = proc.frame_params(y, w, h)
        cw, ch = w // 2, h // 2
        out = np.empty_like(frame)
        mips = fx.sharpen_k > 0 or fx.clarity_k != 0
        self._texture("y", w, h, GL_R8, GL_RED, GL_UNSIGNED_BYTE, y, linear=True, mipmaps=mips)
        self._texture("uv", cw, ch, GL_RG8, GL_RG, GL_UNSIGNED_BYTE, uv)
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
        f = self.f

        prog = self._programs["luma"]
        prog.bind()
        self._bind(prog, 0, "yTex", "y")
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
        self._draw(prog, "out_y", w, h, GL_RED, out[:h])
        prog.release()

        prog = self._programs["chroma"]
        prog.bind()
        self._bind(prog, 0, "uvTex", "uv")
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
        self._draw(prog, "out_uv", cw, ch, GL_RG, out[h:])
        prog.release()
        self._check("apply")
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
                self._ctx.doneCurrent()
        except Exception:
            log.debug("GPU close", exc_info=True)
