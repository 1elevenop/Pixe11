package dev.phonecam

/**
 * How far the PC must turn the stream (degrees clockwise) so it is upright, given how the phone is
 * held. The stream is the sensor's native image, so this is the JPEG_ORIENTATION formula from the
 * Camera2 docs: [deviceOrientation] is a quadrant as OrientationEventListener reports it (0 =
 * natural portrait, 90 = left side up, 180 = upside down, 270 = right side up); a front camera
 * faces the other way, so the device's turn counts backwards (mirrored geometry).
 */
fun streamRotation(deviceOrientation: Int, sensorOrientation: Int, front: Boolean): Int {
    val dev = if (front) -deviceOrientation else deviceOrientation
    return Math.floorMod(sensorOrientation + dev, 360)
}


/**
 * Snaps OrientationEventListener degrees (0..359, or -1 when the phone lies flat) to a quadrant
 * with hysteresis: the quadrant changes only when a reading is more than [HYSTERESIS] degrees from
 * the current quadrant's centre (within 30 of the next one's), so holding the phone near 45 does
 * not flap. Not thread-safe.
 */
class OrientationQuantiser(initial: Int? = null) {
    var quadrant: Int? = initial
        private set

    /** Feeds one reading; returns the quadrant now in force (null until the first real reading). */
    fun update(degrees: Int): Int? {
        if (degrees < 0) return quadrant   // ORIENTATION_UNKNOWN: keep what we had
        val d = Math.floorMod(degrees, 360)
        val q = quadrant
        if (q == null || distance(d, q) > HYSTERESIS) quadrant = Math.floorMod((d + 45) / 90 * 90, 360)
        return quadrant
    }

    private fun distance(a: Int, b: Int): Int {
        val diff = Math.floorMod(a - b, 360)
        return minOf(diff, 360 - diff)
    }

    companion object {
        const val HYSTERESIS = 60
    }
}

/**
 * How the phone is held, fed by OrientationEventListener readings (main thread) and read from the
 * control thread. Unknown until the first reading: it is deliberately not guessed from the display
 * rotation, which under sensorLandscape is landscape even while the phone is held upright.
 */
class HeldOrientation {
    private val quantiser = OrientationQuantiser()

    @Volatile var quadrant: Int? = null
        private set

    /** One reading; true when the quadrant changed. */
    @Synchronized fun onReading(degrees: Int): Boolean {
        val before = quadrant
        quadrant = quantiser.update(degrees)
        return quadrant != before
    }

    /** STATUS `rotation` for a camera, or null while the orientation is unknown. */
    fun rotation(sensorOrientation: Int, front: Boolean): Int? =
        quadrant?.let { streamRotation(it, sensorOrientation, front) }
}
