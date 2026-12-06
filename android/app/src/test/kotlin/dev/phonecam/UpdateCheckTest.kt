package dev.phonecam

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateCheckTest {
    private fun api(tag: String = "v9.1.0", draft: Boolean = false, pre: Boolean = false, apk: Boolean = true) =
        JSONObject()
            .put("tag_name", tag).put("draft", draft).put("prerelease", pre).put("body", "## New\n- faster")
            .put("html_url", "https://github.com/1elevenop/Pixe11/releases/tag/$tag")
            .put("assets", JSONArray().apply {
                put(JSONObject().put("name", "Pixe11-windows.zip").put("browser_download_url", "https://x/zip"))
                if (apk) put(JSONObject().put("name", "Pixe11-android.apk").put("browser_download_url", "https://x/apk"))
            })

    @Test fun parsesVersions() {
        assertEquals(listOf(0, 3, 0), UpdateCheck.parseVersion("v0.3.0"))
        assertEquals(listOf(0, 3, 0), UpdateCheck.parseVersion("0.3"))
        assertEquals(listOf(1, 0, 0), UpdateCheck.parseVersion(" 1 "))
        assertNull(UpdateCheck.parseVersion("v1.0-beta"))
        assertNull(UpdateCheck.parseVersion("nightly"))
    }

    @Test fun comparesNumbersNotText() {
        assertTrue(UpdateCheck.isNewer("0.10.0", "0.9.9"))
        assertTrue(UpdateCheck.isNewer("v1.0.0", "0.99.0"))
        assertFalse(UpdateCheck.isNewer("0.2.0", "0.2.0"))
        assertFalse(UpdateCheck.isNewer("0.1.9", "0.2.0"))
        assertFalse(UpdateCheck.isNewer("garbage", "0.2.0"))
    }

    @Test fun picksTheApk() {
        val r = UpdateCheck.releaseFromApi(api())!!
        assertEquals("9.1.0", r.version)
        assertEquals("https://x/apk", r.apkUrl)
        assertEquals("## New\n- faster", r.notes)
    }

    @Test fun withoutApkLinksThePage() {
        assertEquals("https://github.com/1elevenop/Pixe11/releases/tag/v9.1.0", UpdateCheck.releaseFromApi(api(apk = false))!!.apkUrl)
    }

    @Test fun ignoresDraftsPreReleasesAndOddTags() {
        assertNull(UpdateCheck.releaseFromApi(api(draft = true)))
        assertNull(UpdateCheck.releaseFromApi(api(pre = true)))
        assertNull(UpdateCheck.releaseFromApi(api(tag = "latest")))
    }

    @Test fun savedReleaseRoundTrips() {
        val r = Release("9.1.0", "notes", "https://x/page", "https://x/apk")
        assertEquals(r, Release.fromJson(r.toJson()))
        assertNull(Release.fromJson(""))
        assertNull(Release.fromJson("{bad"))
    }

    @Test fun plainNotes() {
        assertEquals("New\n• faster", UpdateCheck.plainNotes("## New\n- **faster**"))
        assertEquals("see docs (https://x)", UpdateCheck.plainNotes("see [docs](https://x)"))
    }
}
