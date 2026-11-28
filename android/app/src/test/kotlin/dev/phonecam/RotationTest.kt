package dev.phonecam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RotationTest {
    // Device orientation as OrientationEventListener reports it: 0 = natural portrait, 90 = left
    // side up, 180 = upside down, 270 = right side up (top of the phone to the left).

    @Test fun backCameraSensor90() {
        // 270 is the v1 landscape the app was locked to: that stream needed no rotation.
        assertEquals(90, streamRotation(0, 90, front = false))
        assertEquals(180, streamRotation(90, 90, front = false))
        assertEquals(270, streamRotation(180, 90, front = false))
        assertEquals(0, streamRotation(270, 90, front = false))
    }

    @Test fun frontCameraSensor270IsMirroredGeometry() {
        assertEquals(270, streamRotation(0, 270, front = true))
        assertEquals(180, streamRotation(90, 270, front = true))
        assertEquals(90, streamRotation(180, 270, front = true))
        assertEquals(0, streamRotation(270, 270, front = true))   // same landscape as the back camera's 0
    }

    @Test fun otherSensorOrientations() {
        assertEquals(270, streamRotation(0, 270, front = false))
        assertEquals(0, streamRotation(90, 270, front = false))
        assertEquals(90, streamRotation(0, 90, front = true))
        assertEquals(0, streamRotation(90, 90, front = true))
        assertEquals(0, streamRotation(0, 0, front = false))
    }

    @Test fun heldOrientationIsUnknownUntilTheFirstReading() {
        // Regression: the service seeded the orientation from the display rotation. Under
        // sensorLandscape the display was ROTATION_270 while the phone was held upright, so the
        // back camera reported 180 instead of 90.
        val held = HeldOrientation()
        assertNull(held.quadrant)
        assertNull(held.rotation(90, front = false))
        assertEquals(false, held.onReading(-1))   // flat: still unknown
        assertNull(held.rotation(90, front = false))
    }

    @Test fun heldUprightGives90ForTheBackCamera() {
        val held = HeldOrientation()
        assertEquals(true, held.onReading(355))   // what the Redmi Note 8 Pro reports held upright
        assertEquals(90, held.rotation(90, front = false))
        assertEquals(270, held.rotation(270, front = true))
        assertEquals(false, held.onReading(356))  // same quadrant: no change
        assertEquals(true, held.onReading(265))   // turned to landscape (top to the left)
        assertEquals(0, held.rotation(90, front = false))
    }

    @Test fun quantiserStartsAtNearestQuadrant() {
        assertEquals(0, OrientationQuantiser().update(10))
        assertEquals(0, OrientationQuantiser().update(350))
        assertEquals(90, OrientationQuantiser().update(80))
        assertEquals(270, OrientationQuantiser().update(250))
    }

    @Test fun quantiserSeededWithAQuadrant() {
        val q = OrientationQuantiser(initial = 270)
        assertEquals(270, q.quadrant)
        assertEquals(270, q.update(320))   // only 50 from 270
        assertEquals(0, q.update(335))     // past 60 from 270
    }

    @Test fun hysteresisNeedsMoreThan60FromTheCurrentCentre() {
        val q = OrientationQuantiser()
        assertEquals(0, q.update(0))
        assertEquals(0, q.update(45))    // the plain rounding boundary: no flap
        assertEquals(0, q.update(60))
        assertEquals(90, q.update(61))
        assertEquals(90, q.update(40))   // back past 45 but within 60 of 90: stays
        assertEquals(90, q.update(31))
        assertEquals(0, q.update(29))
        assertEquals(0, q.update(300))   // exactly 60 the other way
        assertEquals(270, q.update(299))
    }

    @Test fun wrapsAroundZero() {
        val q = OrientationQuantiser(initial = 0)
        assertEquals(0, q.update(359))
        assertEquals(0, q.update(301))
        val r = OrientationQuantiser(initial = 270)
        assertEquals(270, r.update(329))
        assertEquals(0, r.update(331))
        assertEquals(0, r.update(5))
    }

    @Test fun bigJumpsGoToTheNearestQuadrant() {
        val q = OrientationQuantiser(initial = 0)
        assertEquals(180, q.update(170))   // flipped upside down in one reading
        assertEquals(90, q.update(100))    // 80 from 180: nearest is 90
    }

    @Test fun unknownOrientationKeepsTheQuadrant() {
        val q = OrientationQuantiser()
        assertNull(q.quadrant)
        assertNull(q.update(-1))           // ORIENTATION_UNKNOWN (phone flat) before any reading
        assertEquals(90, q.update(90))
        assertEquals(90, q.update(-1))
    }
}
