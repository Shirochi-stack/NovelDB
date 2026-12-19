import XCTest
@testable import NpiaCore

final class ChineseScriptTests: XCTestCase {
    func testConvertsTraditionalCharactersAndLeavesTheRest() {
        XCTAssertEqual(ChineseScript.toSimplified("<p>第一章 這裡說話 abc</p>"), "<p>第一章 这里说话 abc</p>")
        XCTAssertEqual(ChineseScript.toSimplified(""), "")
    }

    func testOnlyTwkanIsAScriptHost() {
        XCTAssertTrue(ChineseScript.isScriptHost("https://twkan.com/book/82888.html"))
        XCTAssertTrue(ChineseScript.isScriptHost("https://m.twkan.com/book/1.html"))
        XCTAssertFalse(ChineseScript.isScriptHost("https://nottwkan.com/"))
        XCTAssertFalse(ChineseScript.isScriptHost("not a url"))
    }

    func testTheChoiceRoundTripsThroughTheDesktopConfig() {
        XCTAssertEqual(AppSettings().sources.twkanScript, ChineseScript.traditional)
        let (simplified, _) = DesktopConfig.importConfig(["ext_twkan_script": "simplified"])
        XCTAssertEqual(simplified.sources.twkanScript, ChineseScript.simplified)
        XCTAssertEqual(DesktopConfig.exportConfig(simplified)["ext_twkan_script"] as? String, "simplified")
        XCTAssertEqual(DesktopConfig.importConfig(["ext_twkan_script": "bogus"]).0.sources.twkanScript, ChineseScript.traditional)
    }
}
