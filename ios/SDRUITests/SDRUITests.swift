import XCTest

/// Walks through the app against a real server and keeps a screenshot of every screen.
/// Choose the server with TEST_RUNNER_SDR_SERVER=https://your.server when running xcodebuild.
final class SDRUITests: XCTestCase {
    private var app: XCUIApplication!
    private let server = ProcessInfo.processInfo.environment["SDR_SERVER"] ?? "http://localhost:8080"

    override func setUp() { continueAfterFailure = true }

    private func launch(_ address: String, _ extra: [String] = []) {
        app = XCUIApplication()
        app.launchArguments = ["-uitest-server", address] + extra
        app.launch()
    }

    private func shot(_ name: String) {
        let picture = XCTAttachment(screenshot: app.screenshot())
        picture.name = name
        picture.lifetime = .keepAlways
        add(picture)
    }

    private func settle(_ seconds: Double = 2) { Thread.sleep(forTimeInterval: seconds) }

    /// Wide screens show the tabs as plain buttons at the top instead of a tab bar.
    private func tab(_ name: String) {
        let bar = app.tabBars.buttons[name]
        (bar.waitForExistence(timeout: 0.5) ? bar : app.buttons[name].firstMatch).tap()
    }

    func testAddServer() {
        launch("https://none")
        let add = app.buttons.matching(NSPredicate(format: "label IN {'Add a server', 'Another server'}")).firstMatch
        XCTAssertTrue(add.waitForExistence(timeout: 10))
        shot("welcome")
        add.tap()
        let address = app.textFields["address"]
        XCTAssertTrue(address.waitForExistence(timeout: 10))
        address.tap()
        address.typeText("example.com")
        app.buttons["Connect"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["failure"].waitForExistence(timeout: 40), "a site that isn't an SDR server must be refused")
        shot("add-refused")
        address.tap()
        address.press(forDuration: 1.2)
        if app.menuItems["Select All"].waitForExistence(timeout: 3) { app.menuItems["Select All"].tap() }
        address.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 14) + server.replacingOccurrences(of: "https://", with: ""))
        app.buttons["Connect"].tap()
        XCTAssertTrue(app.switches["Scanner"].waitForExistence(timeout: 40) || app.staticTexts["Scanner"].waitForExistence(timeout: 5))
        shot("connected")
    }

    func testLiveAndPlayback() {
        launch(server)
        XCTAssertTrue(app.staticTexts["Live"].waitForExistence(timeout: 40), "the live connection never came up")
        settle()
        shot("live")
        tab("Recordings")
        XCTAssertTrue(app.cells.firstMatch.waitForExistence(timeout: 30))
        shot("recordings")
        app.segmentedControls.buttons["Voice"].tap()
        settle(3)
        shot("recordings-voice")
        // Servers delete recordings without speech soon after they arrive; weather radio stays.
        let weather = app.cells.containing(NSPredicate(format: "label CONTAINS 'NOAA'")).firstMatch
        (weather.exists ? weather : app.cells.firstMatch).tap()
        let play = app.buttons["play"].firstMatch
        XCTAssertTrue(play.waitForExistence(timeout: 30))
        settle(3)
        shot("recording")
        play.tap()
        XCTAssertTrue(app.buttons["Close player"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.buttons["Pause"].firstMatch.waitForExistence(timeout: 20), "the recording never started playing")
        settle(1)
        shot("playing")
        app.swipeUp()
        settle(2)
        shot("recording-lower")
        app.buttons["Close player"].tap()
    }

    func testFilters() {
        launch(server)
        tab("Recordings")
        XCTAssertTrue(app.cells.firstMatch.waitForExistence(timeout: 30))
        app.buttons["Filters"].tap()
        settle(1)
        shot("filters")
        app.buttons["Show"].tap()
        XCTAssertTrue(app.cells.firstMatch.waitForExistence(timeout: 30))
    }

    func testMapAndSpectrum() {
        launch(server)
        tab("Map")
        settle(8)
        shot("map")
        tab("Spectrum")
        settle(12)
        shot("spectrum")
    }

    func testSatelliteMap() {
        launch(server, ["-mapLayers", "Satellites"])
        tab("Map")
        let next = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Next pass' OR label BEGINSWITH 'Overhead now'")).firstMatch
        XCTAssertTrue(next.waitForExistence(timeout: 30))
        shot("satellites-before")
        next.tap()
        XCTAssertTrue(app.buttons["Show pass"].waitForExistence(timeout: 5))
        settle(6)
        shot("satellites-pass")
        XCTAssertTrue(app.buttons["Show pass"].exists, "the satellite stays picked")
        tab("More")
        let row = app.buttons["Satellite passes"].firstMatch
        for _ in 0..<4 where !row.isHittable { app.swipeUp() }
        row.tap()
        let pass = app.buttons.matching(NSPredicate(format: "label CONTAINS '° high'")).firstMatch
        XCTAssertTrue(pass.waitForExistence(timeout: 20))
        pass.tap()
        settle(3)
        app.swipeUp()
        settle(4)
        shot("pass-detail-map")
    }

    private func walk(_ pages: [String], wait: Double = 5, _ extra: [String] = []) {
        launch(server, extra)
        tab("More")
        for page in pages {
            let row = app.buttons[page].firstMatch
            for _ in 0..<4 where !row.isHittable { app.swipeUp() }
            guard row.waitForExistence(timeout: 5) else { XCTFail("no row for \(page)"); continue }
            row.tap()
            settle(wait)
            XCTAssertEqual(app.state, .runningForeground, page)
            shot(page)
            tab("More") // a second tap on the tab goes back to its first page
            settle(0.7)
            for _ in 0..<2 { app.swipeDown() }
        }
    }

    func testListeningPages() { walk(["Saved frequencies", "Repeaters", "Look up a callsign", "Compare recordings"]) }
    func testAirPages() { walk(["On the air now", "FT8 and WSPR", "Propagation"]) }
    func testPasses() { walk(["Satellite passes"], wait: 12) }
    func testMoreAirPages() { walk(["APRS packets", "Pictures (SSTV)", "Weather"]) }
    func testHistoryPages() { walk(["Activity by hour", "Logbook", "Alerts"]) }
    func testServerPages() { walk(["Station status", "Settings"], wait: 8) }
    func testSlowPages() { walk(["Tags", "Statistics"], wait: 50) }
}
