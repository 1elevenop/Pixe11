package dev.phonecam.camera

/** Pure size/fps selection logic (no Android types) shared by HELLO, validation and the camera. */

data class Size2(val width: Int, val height: Int)

/** One streamable size as advertised in HELLO: `[w, h, maxFps]`. */
data class SizeCap(val width: Int, val height: Int, val maxFps: Int)

/** The only sizes the protocol allows, smallest first. */
val STREAM_SIZES = listOf(Size2(1280, 720), Size2(1920, 1080), Size2(3840, 2160))

/** The only frame rates the protocol allows. */
val STREAM_FPS = listOf(30, 60)

/**
 * Highest protocol fps for one output size, or null when not even 30 works. An fps qualifies when
 * some AE target range contains it, the sensor's minimum frame duration for the size allows it
 * ([minFrameDurationNs] <= 0 means unknown / no limit), and the encoder supports it.
 */
fun maxStreamFps(aeRanges: List<IntRange>, minFrameDurationNs: Long, encoderSupports: (Int) -> Boolean): Int? =
    STREAM_FPS.sortedDescending().firstOrNull { fps ->
        aeRanges.any { fps in it } &&
            (minFrameDurationNs <= 0 || 1e9 / minFrameDurationNs >= fps - 0.5) &&
            encoderSupports(fps)
    }

/** [STREAM_SIZES] that the camera can output and the encoder can take, with their max fps. */
fun streamSizeCaps(
    cameraSizes: List<Size2>,
    aeRanges: List<IntRange>,
    minFrameDurationNs: (Size2) -> Long,
    encoderSupports: (Size2, Int) -> Boolean,
): List<SizeCap> = STREAM_SIZES.filter { it in cameraSizes }.mapNotNull { s ->
    maxStreamFps(aeRanges, minFrameDurationNs(s)) { fps -> encoderSupports(s, fps) }
        ?.let { SizeCap(s.width, s.height, it) }
}

/** Union of per-codec [SizeCap] lists: every size any codec can do, at the best fps, in [STREAM_SIZES] order. */
fun mergeSizeCaps(perCodec: Collection<List<SizeCap>>): List<SizeCap> {
    val all = perCodec.flatten()
    return STREAM_SIZES.mapNotNull { s ->
        all.filter { it.width == s.width && it.height == s.height }.maxByOrNull { it.maxFps }
    }
}

/**
 * AE target fps range for a stream at [fps]: the fixed range `[fps, fps]` when offered, otherwise the
 * range containing [fps] with the highest lower bound (steadiest frame rate), ties broken by the
 * smaller upper bound. Null when no range contains [fps].
 */
fun chooseAeRange(ranges: List<IntRange>, fps: Int): IntRange? {
    ranges.firstOrNull { it.first == fps && it.last == fps }?.let { return it }
    return ranges.filter { fps in it }.sortedWith(compareBy({ -it.first }, { it.last })).firstOrNull()
}

/**
 * Preview output size: the largest of [sizes] with the aspect ratio [aspectW]:[aspectH] that fits in
 * [maxW]x[maxH] (camera guarantees PREVIEW streams up to 1080p alongside a RECORD stream); if none
 * has that aspect, the largest size that fits; null if nothing fits.
 */
fun choosePreviewSize(sizes: List<Size2>, aspectW: Int, aspectH: Int, maxW: Int = 1920, maxH: Int = 1080): Size2? {
    val fitting = sizes.filter { it.width <= maxW && it.height <= maxH }
    val byArea = compareByDescending<Size2> { it.width.toLong() * it.height }
    val sameAspect = fitting.filter { it.width.toLong() * aspectH == it.height.toLong() * aspectW }
    return sameAspect.sortedWith(byArea).firstOrNull() ?: fitting.sortedWith(byArea).firstOrNull()
}
