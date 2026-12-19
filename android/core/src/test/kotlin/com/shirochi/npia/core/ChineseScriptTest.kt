package com.shirochi.npia.core

import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ChineseScriptTest {
    @Test
    fun convertsTraditionalCharactersAndLeavesTheRest() {
        assertEquals("<p>第一章 这里说话 abc</p>", ChineseScript.toSimplified("<p>第一章 這裡說話 abc</p>"))
        assertEquals("", ChineseScript.toSimplified(""))
    }

    @Test
    fun onlyTwkanIsAScriptHost() {
        assertTrue(ChineseScript.isScriptHost("https://twkan.com/book/82888.html"))
        assertTrue(ChineseScript.isScriptHost("https://m.twkan.com/book/1.html"))
        assertFalse(ChineseScript.isScriptHost("https://nottwkan.com/"))
        assertFalse(ChineseScript.isScriptHost("not a url"))
    }

    @Test
    fun theChoiceRoundTripsThroughTheDesktopConfig() {
        assertEquals(ChineseScript.TRADITIONAL, AppSettings().sources.twkanScript)
        val (simplified, _) = DesktopConfig.import("""{"ext_twkan_script": "simplified"}""")
        assertEquals(ChineseScript.SIMPLIFIED, simplified.sources.twkanScript)
        assertEquals("simplified", DesktopConfig.export(simplified)["ext_twkan_script"]!!.jsonPrimitive.content)
        assertEquals(ChineseScript.TRADITIONAL, DesktopConfig.import("""{"ext_twkan_script": "bogus"}""").first.sources.twkanScript)
    }
}
