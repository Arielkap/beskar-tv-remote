import Foundation
import Testing
@testable import BeskarTVCore

@Test func testPinValidation() {
    #expect(InputValidator.isValidPin("0429"))
    #expect(InputValidator.isValidPin(" 1234 "))
    #expect(!InputValidator.isValidPin("123"))
    #expect(!InputValidator.isValidPin("12345"))
    #expect(!InputValidator.isValidPin("12ab"))
}

@Test func testRemoteTextSanitization() {
    #expect(InputValidator.sanitizeRemoteText("Severance S02") == "Severance S02")
    #expect(InputValidator.sanitizeRemoteText("Zażółć gęślą jaźń") == "Zażółć gęślą jaźń")
    #expect(InputValidator.sanitizeRemoteText("") == nil)
    #expect(InputValidator.sanitizeRemoteText("bad\nline") == nil)
    #expect(InputValidator.sanitizeRemoteText("ctrl\u{001B}seq") == nil)
    #expect(InputValidator.sanitizeRemoteText(String(repeating: "a", count: 513)) == nil)
}

@Test func testDecodeStatusEnvelope() throws {
    let json = """
    {
      "ok": true,
      "data": {
        "state": "ready",
        "selected_device": {
          "id": "ATV-1",
          "name": "Living Room TV",
          "model": "AppleTV18,1",
          "paired_protocols": ["companion"]
        },
        "devices": [
          {
            "id": "ATV-1",
            "name": "Living Room TV",
            "model": "AppleTV18,1",
            "address": "127.0.0.1",
            "paired_protocols": ["companion"],
            "selected": true
          }
        ],
        "connected": true,
        "power_state": "on",
        "app": { "name": "Swiftfin", "identifier": "org.jellyfin.swiftfin" },
        "playing": {
          "title": "Episode 1",
          "device_state": "playing",
          "position": 42,
          "total_time": 600
        }
      }
    }
    """.data(using: .utf8)!

    let decoded = try JSONDecoder().decode(DaemonEnvelope<RemoteStatus>.self, from: json)
    #expect(decoded.ok)
    #expect(decoded.data?.state == "ready")
    #expect(decoded.data?.app?.name == "Swiftfin")
    #expect(decoded.data?.playing?.position == 42)
}
