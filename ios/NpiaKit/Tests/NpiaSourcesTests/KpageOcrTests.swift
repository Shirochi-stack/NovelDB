import XCTest
import NpiaCore
@testable import NpiaSources

final class KpageOcrTests: XCTestCase {
    func testTitleCardsFromRealEpisodesAreFound() {
        let druid = "사상 최강의 드루이드"
        // Title and episode in brackets; the author's own chapter name under it stays.
        XCTAssertEqual(1, KpageOcr.titleCard(["사상 최강의 드루이드 (3)", "게임이 과연 돈이 될까 (2)", "무시무시한 덩치에서"],
                                             novelTitle: druid, chapterTitles: ["사상 최강의 드루이드 (3)"]))
        // Title and a zero-padded episode with 화; "1. ..." is the chapter name.
        XCTAssertEqual(1, KpageOcr.titleCard(["나 빼고 다 뉴비 002화", "1. 마나소드 오프라인!", "본문"],
                                             novelTitle: "나 빼고 다 뉴비", chapterTitles: ["나 빼고 다 뉴비 2화"]))
        // Title alone, then volume and episode on the next line.
        XCTAssertEqual(2, KpageOcr.titleCard(["SSS급 뽑기 플레이어", "- 1권 5화", "본문"],
                                             novelTitle: "SSS급 뽑기 플레이어", chapterTitles: ["SSS급 뽑기 플레이어 5화"]))
        // The marker on the third line takes the second with it.
        XCTAssertEqual(3, KpageOcr.titleCard(["SSS급 뽑기 플레이어", "부제", "5화", "본문"],
                                             novelTitle: "SSS급 뽑기 플레이어", chapterTitles: []))
        XCTAssertEqual(1, KpageOcr.titleCard(["002", "본문"], novelTitle: "아무 소설", chapterTitles: []))
        // A title with no marker after it stays, and so does a chapter that opens with prose.
        XCTAssertEqual(0, KpageOcr.titleCard(["SSS급 뽑기 플레이어", "본문이 이어진다.", "더 많은 본문"],
                                             novelTitle: "SSS급 뽑기 플레이어", chapterTitles: []))
        XCTAssertEqual(0, KpageOcr.titleCard(["나는 돈을 많이 벌어야 한다.", "3"],
                                             novelTitle: druid, chapterTitles: ["사상 최강의 드루이드 (1)"]))
        // A misread character in the title still counts.
        XCTAssertEqual(1, KpageOcr.titleCard(["사상 최강의 드르이드 (3)", "본문"], novelTitle: druid, chapterTitles: []))
        // OCR dropped the opening bracket.
        XCTAssertEqual(1, KpageOcr.titleCard(["사상 최강의 드루이드 3)", "본문"], novelTitle: druid, chapterTitles: []))
        // A long title set over two lines, the episode on the third.
        let rogue = "빙의한 망나니가 알고 보니 무림 흑막"
        let card = ["빙의한 망나니가", "알고 보니 무림 흑막", "2화", "이건 또 뭔 소리래?"]
        XCTAssertEqual(3, KpageOcr.titleCard(card, novelTitle: rogue, chapterTitles: ["빙의한 망나니가 알고 보니 무림 흑막 2화"]))
        XCTAssertEqual(3, KpageOcr.titleCard(card, novelTitle: rogue, chapterTitles: ["2화"]))
        XCTAssertEqual(3, KpageOcr.titleCard(card, novelTitle: rogue, chapterTitles: []))
        XCTAssertEqual(0, KpageOcr.titleCard(["빙의한 망나니가", "어디야?", "본문"], novelTitle: rogue, chapterTitles: []))
    }

    func testTheLineUnderTheCardNamesTheChapter() {
        for line in ["게임이 과연 돈이 될까 (1)", "게임이 과연 돈이 될까(4)", "프롤로그", "1. 마나소드 오프라인!"] {
            XCTAssertEqual(line, KpageOcr.chapterSubtitle(line))
        }
        for line in ["\"어 낯선 천장이다.\"", "“공자님, 정신이 드십니까?”", "나는 돈을 많이 벌어야 한다.", "여기는 어디야?", String(repeating: "가", count: 41), ""] {
            XCTAssertEqual("", KpageOcr.chapterSubtitle(line))
        }
    }

    func testEpisodeMarkers() {
        for line in ["002", "002화", "(3)", "제3화", "#3", "EP.3", "- 1권 5화", "1권 5화", "3회"] {
            XCTAssertTrue(KpageOcr.isNumberLine(line), line)
        }
        for line in ["1. 마나소드 오프라인!", "게임이 과연 돈이 될까 (2)", "3명이 왔다.", ""] {
            XCTAssertFalse(KpageOcr.isNumberLine(line), line)
        }
    }

    func testWrappedLinesJoinLikeTheDesktop() {
        XCTAssertEqual("최강의", KpageOcr.join("최", "강의"))
        XCTAssertEqual("드루이드가 숲으로", KpageOcr.join("드루이드가", "숲으로"))
        XCTAssertEqual("테니까.", KpageOcr.join("테니", "까."))
        let pages = [
            KpageOcr.PageText(paragraphs: ["첫 문단.", "이어지는 문"]),
            KpageOcr.PageText(paragraphs: ["장이다.", "새 문단."], opensParagraph: false),
        ]
        XCTAssertEqual(["첫 문단.", "이어지는 문장이다.", "새 문단."], KpageOcr.joinPages(pages))
    }

    private func page(_ width: Int, _ height: Int, _ paint: (Int, Int) -> UInt32) -> RgbImage {
        RgbImage(width: width, height: height, pixels: (0..<width * height).map { paint($0 % width, $0 / width) })
    }

    func testTextPagesAndPicturesAreTold() {
        // Rows of thin black strokes on white: text.
        let text = page(400, 600) { x, y in
            (10...20).contains(y % 30) && (40...360).contains(x) && x % 6 == 0 ? 0x000000 : 0xFFFFFF
        }
        XCTAssertTrue(KpageOcr.isTextPage(text))
        XCTAssertEqual(20, KpageOcr.cutLines(text).count)
        // A filled coloured block: a picture.
        let picture = page(400, 600) { x, y in
            (50...350).contains(x) && (100...400).contains(y) ? 0x3366AA : 0xFFFFFF
        }
        XCTAssertFalse(KpageOcr.isTextPage(picture))
    }

    func testTheCoverIsRecognisedThoughSavedAgain() {
        func disc(_ x: Int, _ y: Int) -> Bool { (x - 180) * (x - 180) + (y - 200) * (y - 200) < 120 * 120 }
        let cover = page(360, 508) { x, y in disc(x, y) ? 0xDCC828 : 0x1E783C }
        let again = page(360, 508) { x, y in disc(x, y) ? 0xD8C42A : 0x207A3A }
        let other = page(360, 508) { x, _ in x < 180 ? 0xF0F0F0 : 0x1E783C }
        XCTAssertTrue(KpageOcr.samePrint(KpageOcr.pagePrint(cover), KpageOcr.pagePrint(again)))
        XCTAssertFalse(KpageOcr.samePrint(KpageOcr.pagePrint(cover), KpageOcr.pagePrint(other)))
    }

    func testCustomModelIdsResolveLikeAndroid() {
        XCTAssertEqual(OcrModels.resolve(model: "qota", customID: "")?.repo, "atonlee/Qota-OCR")
        XCTAssertEqual(OcrModels.resolve(model: "ppocrv5", customID: "  ")?.dict, "languages/korean/dict.txt")
        XCTAssertNil(OcrModels.resolve(model: "qota", customID: "justaname"))
        let custom = OcrModels.resolve(model: "qota", customID: "https://huggingface.co/owner/name/onnx/")
        XCTAssertEqual(custom?.repo, "owner/name")
        XCTAssertEqual(custom?.model, "onnx")
        XCTAssertEqual(custom?.key, "custom-owner_name_onnx")
    }
}
