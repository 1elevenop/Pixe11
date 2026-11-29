package dev.phonecam.camera

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LensTest {
    @Test fun parsesLensIds() {
        assertEquals(LensId("0", "7"), LensId.parse("0:7"))
        assertEquals(LensId("0", null), LensId.parse("0"))
        assertEquals(LensId(":7", null), LensId.parse(":7"))   // malformed: treated as a plain id
        assertEquals(LensId("0:", null), LensId.parse("0:"))
    }

    @Test fun equivalentFocalLength() {
        assertEquals(22.3, focalEq35(6.3f, 9.792f to 7.344f)!!, 0.1)   // S25 Ultra main
        assertNull(focalEq35(null, 1f to 1f))
        assertNull(focalEq35(6.3f, null))
    }

    @Test fun zoomLabels() {
        assertEquals("0.6×", zoomLabel(0.597))
        assertEquals("1.2×", zoomLabel(1.18))
        assertEquals("3×", zoomLabel(2.74))
        assertEquals("5×", zoomLabel(5.05))
    }

    // Galaxy S25 Ultra (SM-S938B) as measured: public 0 (back, logical), 1 (front), 2 (ultrawide), 3 (front);
    // camera 0 holds lenses 2 (ultrawide), 5 (main), 6 (3x tele) and 7 (5x periscope).
    private fun cam(id: String, facing: String, focal: Float, w: Float, h: Float) =
        CameraCaps(id, facing = facing, focalEq35 = focalEq35(focal, w to h))

    @Test fun namesTheS25UltraLensesAndDropsTheDuplicateMain() {
        val public = listOf(cam("0", "back", 6.3f, 9.792f, 7.344f), cam("1", "front", 3.3f, 4.48f, 3.36f),
            cam("2", "back", 2.2f, 5.712f, 4.284f), cam("3", "front", 3.3f, 3.799f, 2.849f))
        val hidden = listOf(cam("0:5", "back", 6.3f, 9.792f, 7.344f), cam("0:6", "back", 7.9f, 4.48f, 3.36f),
            cam("0:7", "back", 18.6f, 5.712f, 4.284f))
        val out = labelLenses(public, hidden)
        assertEquals(listOf("0", "1", "2", "3", "0:6", "0:7"), out.map { it.id })
        assertEquals(listOf("Back", "Front", "Ultrawide 0.6×", "Front 1.2×", "Tele 3×", "Tele 5×"), out.map { it.label })
    }

    @Test fun phonesWithoutHiddenLensesKeepTheirList() {
        val public = listOf(CameraCaps("0", facing = "back"), CameraCaps("1", facing = "front"))
        val out = labelLenses(public, emptyList())
        assertEquals(listOf("0", "1"), out.map { it.id })
        assertEquals(listOf("Back", "Front"), out.map { it.label })
    }
}
