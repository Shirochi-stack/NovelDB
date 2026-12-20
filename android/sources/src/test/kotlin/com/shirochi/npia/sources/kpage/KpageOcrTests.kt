package com.shirochi.npia.sources.kpage

import com.shirochi.npia.core.RgbImage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class KpageOcrTests {
    @Test
    fun titleCardsFromRealEpisodesAreFound() {
        val druid = "사상 최강의 드루이드"
        // Title and episode in brackets; the author's own chapter name under it stays.
        assertEquals(1, KpageOcr.titleCard(listOf("사상 최강의 드루이드 (3)", "게임이 과연 돈이 될까 (2)", "무시무시한 덩치에서"), druid, listOf("사상 최강의 드루이드 (3)")))
        // Title and a zero-padded episode with 화; "1. ..." is the chapter name.
        assertEquals(1, KpageOcr.titleCard(listOf("나 빼고 다 뉴비 002화", "1. 마나소드 오프라인!", "본문"), "나 빼고 다 뉴비", listOf("나 빼고 다 뉴비 2화")))
        // Title alone, then volume and episode on the next line.
        assertEquals(2, KpageOcr.titleCard(listOf("SSS급 뽑기 플레이어", "- 1권 5화", "본문"), "SSS급 뽑기 플레이어", listOf("SSS급 뽑기 플레이어 5화")))
        // The marker on the third line takes the second with it.
        assertEquals(3, KpageOcr.titleCard(listOf("SSS급 뽑기 플레이어", "부제", "5화", "본문"), "SSS급 뽑기 플레이어", emptyList()))
        assertEquals(1, KpageOcr.titleCard(listOf("002", "본문"), "아무 소설", emptyList()))
        // A title with no marker after it stays, and so does a chapter that opens with prose.
        assertEquals(0, KpageOcr.titleCard(listOf("SSS급 뽑기 플레이어", "본문이 이어진다.", "더 많은 본문"), "SSS급 뽑기 플레이어", emptyList()))
        assertEquals(0, KpageOcr.titleCard(listOf("나는 돈을 많이 벌어야 한다.", "3"), druid, listOf("사상 최강의 드루이드 (1)")))
        // A misread character in the title still counts.
        assertEquals(1, KpageOcr.titleCard(listOf("사상 최강의 드르이드 (3)", "본문"), druid, emptyList()))
        // OCR dropped the opening bracket.
        assertEquals(1, KpageOcr.titleCard(listOf("사상 최강의 드루이드 3)", "본문"), druid, emptyList()))
        // A long title set over two lines, the episode on the third.
        val rogue = "빙의한 망나니가 알고 보니 무림 흑막"
        val card = listOf("빙의한 망나니가", "알고 보니 무림 흑막", "2화", "이건 또 뭔 소리래?")
        assertEquals(3, KpageOcr.titleCard(card, rogue, listOf("빙의한 망나니가 알고 보니 무림 흑막 2화")))
        assertEquals(3, KpageOcr.titleCard(card, rogue, listOf("2화")))
        assertEquals(3, KpageOcr.titleCard(card, rogue, emptyList()))
        assertEquals(0, KpageOcr.titleCard(listOf("빙의한 망나니가", "어디야?", "본문"), rogue, emptyList()))
    }

    @Test
    fun theLineUnderTheCardNamesTheChapter() {
        for (line in listOf("게임이 과연 돈이 될까 (1)", "게임이 과연 돈이 될까(4)", "프롤로그", "1. 마나소드 오프라인!")) {
            assertEquals(line, KpageOcr.chapterSubtitle(line))
        }
        for (line in listOf("\"어 낯선 천장이다.\"", "“공자님, 정신이 드십니까?”", "나는 돈을 많이 벌어야 한다.", "여기는 어디야?", "가".repeat(41), "")) {
            assertEquals("", KpageOcr.chapterSubtitle(line))
        }
    }

    @Test
    fun episodeMarkers() {
        for (line in listOf("002", "002화", "(3)", "제3화", "#3", "EP.3", "- 1권 5화", "1권 5화", "3회")) {
            assertTrue(line, KpageOcr.isNumberLine(line))
        }
        for (line in listOf("1. 마나소드 오프라인!", "게임이 과연 돈이 될까 (2)", "3명이 왔다.", "")) {
            assertFalse(line, KpageOcr.isNumberLine(line))
        }
    }

    @Test
    fun wrappedLinesJoinLikeTheDesktop() {
        assertEquals("최강의", KpageOcr.join("최", "강의"))
        assertEquals("드루이드가 숲으로", KpageOcr.join("드루이드가", "숲으로"))
        assertEquals("테니까.", KpageOcr.join("테니", "까."))
        val pages = listOf(KpageOcr.PageText(listOf("첫 문단.", "이어지는 문")), KpageOcr.PageText(listOf("장이다.", "새 문단."), opensParagraph = false))
        assertEquals(listOf("첫 문단.", "이어지는 문장이다.", "새 문단."), KpageOcr.joinPages(pages))
    }

    private fun page(width: Int, height: Int, paint: (Int, Int) -> Int) =
        RgbImage(width, height, IntArray(width * height) { paint(it % width, it / width) })

    @Test
    fun textPagesAndPicturesAreTold() {
        // Rows of thin black strokes on white: text.
        val text = page(400, 600) { x, y -> if (y % 30 in 10..20 && x in 40..360 && x % 6 == 0) 0x000000 else 0xFFFFFF }
        assertTrue(KpageOcr.isTextPage(text))
        assertEquals(20, KpageOcr.cutLines(text).size)
        // A filled coloured block: a picture.
        val picture = page(400, 600) { x, y -> if (x in 50..350 && y in 100..400) 0x3366AA else 0xFFFFFF }
        assertFalse(KpageOcr.isTextPage(picture))
    }

    @Test
    fun theCoverIsRecognisedThoughSavedAgain() {
        val cover = page(360, 508) { x, y -> if ((x - 180) * (x - 180) + (y - 200) * (y - 200) < 120 * 120) 0xDCC828 else 0x1E783C }
        val again = page(360, 508) { x, y -> if ((x - 180) * (x - 180) + (y - 200) * (y - 200) < 120 * 120) 0xD8C42A else 0x207A3A }
        val other = page(360, 508) { x, _ -> if (x < 180) 0xF0F0F0 else 0x1E783C }
        assertTrue(KpageOcr.samePrint(KpageOcr.pagePrint(cover), KpageOcr.pagePrint(again)))
        assertFalse(KpageOcr.samePrint(KpageOcr.pagePrint(cover), KpageOcr.pagePrint(other)))
    }
}
