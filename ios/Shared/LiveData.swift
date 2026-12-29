import Foundation

/// Het stukje van /api/live dat de widget laat zien.
struct LiveSnapshot: Codable, Equatable {
    var solarW: Double?
    var houseW: Double?
    var gridW: Double?        // positief = van het net, negatief = terug naar het net
    var heatpumpW: Double?
    var roomTemp: Double?
    var roomTarget: Double?
    var priceNow: Double?     // euro per kWh, alles inbegrepen
    var priceLevel: String?   // "goedkoop", "gemiddeld" of "duur"
    var todaySolarWh: Double?
    var todayHouseWh: Double?
    var hasBattery: Bool?     // nil in cijfers die een oudere versie van de app heeft bewaard
    var batterySoc: Double?   // procent
    var batteryW: Double?     // positief = laadt, negatief = levert aan het huis
    var updated: Date

    static let placeholder = LiveSnapshot(
        solarW: 1240, houseW: 860, gridW: -380, heatpumpW: 420, roomTemp: 17.1, roomTarget: 17.2,
        priceNow: 0.31, priceLevel: "gemiddeld", todaySolarWh: 4200, todayHouseWh: 12800, updated: Date())
}

enum LiveAPI {
    static func fetch() async throws -> LiveSnapshot {
        var request = URLRequest(url: AppConfig.baseURL.appendingPathComponent("api/live"))
        request.timeoutInterval = 15
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        guard let root = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw URLError(.cannotParseResponse)
        }
        let now = root["now"] as? [String: Any] ?? [:]
        let price = (root["price"] as? [String: Any])?["now"] as? [String: Any]
        let today = root["today"] as? [String: Any] ?? [:]
        let room = (now["heating_rooms"] as? [[String: Any]])?.first

        func num(_ value: Any?) -> Double? { (value as? NSNumber)?.doubleValue }

        return LiveSnapshot(
            solarW: num(now["solar_w"]),
            houseW: num(now["house_w"]),
            gridW: num(now["grid_w"]),
            heatpumpW: num(now["heatpump_w"]),
            roomTemp: num(room?["room_temp"]) ?? num(now["room_temp"]),
            roomTarget: num(room?["target"]),
            priceNow: num(price?["all_in"]),
            priceLevel: price?["level"] as? String,
            todaySolarWh: num(today["solar_wh"]),
            todayHouseWh: num(today["house_wh"]),
            hasBattery: now["battery_configured"] as? Bool,
            batterySoc: num(now["soc"]),
            batteryW: num(now["battery_w"]),
            updated: Date())
    }
}

/// Notatie zoals in de webapp: "860 W", "1,2 kW", "31 ct", "17,1 °C".
enum Fmt {
    private static let nl = Locale(identifier: "nl_NL")

    static func power(_ w: Double?) -> String {
        guard let w else { return "–" }
        let a = abs(w)
        if a < 1000 { return "\(Int(a.rounded())) W" }
        return (a / 1000).formatted(.number.precision(.fractionLength(1)).locale(nl)) + " kW"
    }

    static func cents(_ eur: Double?) -> String {
        guard let eur else { return "–" }
        return "\(Int((eur * 100).rounded())) ct"
    }

    static func temp(_ t: Double?) -> String {
        guard let t else { return "–" }
        return t.formatted(.number.precision(.fractionLength(1)).locale(nl)) + " °C"
    }

    static func percent(_ p: Double?) -> String {
        guard let p else { return "–" }
        return "\(Int(p.rounded()))%"
    }

    static func kwh(_ wh: Double?) -> String {
        wh == nil ? "–" : kwhNumber(wh) + " kWh"
    }

    /// Alleen het getal, voor als de eenheid er apart achter staat.
    static func kwhNumber(_ wh: Double?) -> String {
        guard let wh else { return "–" }
        return (wh / 1000).formatted(.number.precision(.fractionLength(1)).locale(nl))
    }
}
