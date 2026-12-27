import SwiftUI
import WidgetKit

struct LiveEntry: TimelineEntry {
    let date: Date
    let snapshot: LiveSnapshot?
    let stale: Bool   // laatste ophaalpoging mislukt, dit is de vorige stand
}

struct LiveProvider: TimelineProvider {
    private let cacheKey = "lastSnapshot"

    func placeholder(in context: Context) -> LiveEntry {
        LiveEntry(date: Date(), snapshot: .placeholder, stale: false)
    }

    func getSnapshot(in context: Context, completion: @escaping (LiveEntry) -> Void) {
        if context.isPreview { return completion(placeholder(in: context)) }
        Task { completion(await load()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<LiveEntry>) -> Void) {
        Task {
            let entry = await load()
            // iOS bepaalt zelf hoe vaak een widget echt ververst; elk kwartier vragen is het gangbare maximum.
            completion(Timeline(entries: [entry], policy: .after(Date().addingTimeInterval(15 * 60))))
        }
    }

    private func load() async -> LiveEntry {
        do {
            let snapshot = try await LiveAPI.fetch()
            if let data = try? JSONEncoder().encode(snapshot) { UserDefaults.standard.set(data, forKey: cacheKey) }
            return LiveEntry(date: Date(), snapshot: snapshot, stale: false)
        } catch {
            let cached = UserDefaults.standard.data(forKey: cacheKey)
                .flatMap { try? JSONDecoder().decode(LiveSnapshot.self, from: $0) }
            return LiveEntry(date: Date(), snapshot: cached, stale: true)
        }
    }
}

struct LiveWidgetView: View {
    @Environment(\.widgetFamily) private var family
    let entry: LiveEntry

    var body: some View {
        Group {
            if let s = entry.snapshot {
                switch family {
                case .systemMedium: medium(s)
                default: small(s)
                }
            } else {
                VStack(spacing: 6) {
                    Image(systemName: "wifi.exclamationmark").font(.title2)
                    Text("Geen verbinding").font(.caption.bold())
                    Text("Staat Tailscale aan?").font(.caption2).foregroundStyle(.secondary)
                }
            }
        }
        .containerBackground(for: .widget) { Color(uiColor: .widgetBackground) }
    }

    private func small(_ s: LiveSnapshot) -> some View {
        today(s)
    }

    private func medium(_ s: LiveSnapshot) -> some View {
        HStack(spacing: 16) {
            today(s)
            Rectangle().fill(Color.primary.opacity(0.12)).frame(width: 1)
            VStack(alignment: .leading, spacing: 0) {
                header(entry.stale ? "Laatste stand" : "Nu")
                Spacer(minLength: 2)
                row("sun.max.fill", .widgetSun, "Zon", Fmt.power(s.solarW))
                Spacer(minLength: 2)
                row("house.fill", .widgetHouse, "Huis", Fmt.power(s.houseW))
                Spacer(minLength: 2)
                if s.hasBattery == true {
                    batteryRow(s)
                    Spacer(minLength: 2)
                }
                row("eurosign.circle", .primary, "Stroom", Fmt.cents(s.priceNow))
                Spacer(minLength: 2)
                row("thermometer.medium", .primary, "Kamer", Fmt.temp(s.roomTemp))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// Opgewekt en verbruikt vandaag. De langste balk is vol, de andere staat in verhouding.
    private func today(_ s: LiveSnapshot) -> some View {
        let top = max(s.todaySolarWh ?? 0, s.todayHouseWh ?? 0)
        // Op kleine iPhones (SE) is de widget lager: dan een kleiner cijfer in plaats van afgesneden tekst.
        return ViewThatFits(in: .vertical) {
            ForEach([24, 21, 18] as [CGFloat], id: \.self) { size in
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 4) {
                        header(dayName(s))
                        Spacer(minLength: 2)
                        if entry.stale { staleMark(s) }
                    }
                    Spacer(minLength: 2)
                    total("sun.max.fill", .widgetSun, "Opgewekt", s.todaySolarWh, top, size)
                    Spacer(minLength: 2)
                    total("house.fill", .widgetHouse, "Verbruikt", s.todayHouseWh, top, size)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func total(_ icon: String, _ color: Color, _ label: String, _ wh: Double?, _ top: Double,
                       _ size: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 5) {
                Image(systemName: icon).foregroundStyle(color).frame(width: 17)
                Text(label).foregroundStyle(.secondary)
            }
            .font(.system(size: 13, weight: .medium))
            Text(Fmt.kwh(wh))
                .font(.system(size: size, weight: .bold))
                .monospacedDigit()
            bar(top > 0 ? max(wh ?? 0, 0) / top : 0, color).padding(.top, 2)
        }
        .lineLimit(1)
        .minimumScaleFactor(0.7)
        .accessibilityElement(children: .combine)
    }

    private func bar(_ part: Double, _ color: Color) -> some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.primary.opacity(0.12))
                if part > 0 { Capsule().fill(color).frame(width: max(geo.size.width * part, 7)) }
            }
        }
        .frame(height: 7)
        .accessibilityHidden(true)
    }

    /// Alleen als er een batterij is aangesloten: hoe vol hij is, met een bliksem terwijl hij laadt.
    private func batteryRow(_ s: LiveSnapshot) -> some View {
        let charging = (s.batteryW ?? 0) > 25  // zelfde grens als in de webapp
        let step = Int(((s.batterySoc ?? 0) / 25).rounded()) * 25
        return row(charging ? "bolt.fill" : "battery.\(min(max(step, 0), 100))", .widgetBattery, "Batterij",
                   Fmt.percent(s.batterySoc), upright: !charging)
            .accessibilityLabel(Text("Batterij \(Fmt.percent(s.batterySoc)) vol\(charging ? ", laadt" : "")"))
    }

    private func row(_ icon: String, _ color: Color, _ label: String, _ value: String,
                     upright: Bool = false) -> some View {
        HStack(spacing: 5) {
            // Een liggende batterij is breder dan de andere tekens; rechtop past hij, net als in de webapp.
            Image(systemName: icon).foregroundStyle(color)
                .rotationEffect(.degrees(upright ? -90 : 0)).frame(width: 17, height: 17)
            Text(label).foregroundStyle(.secondary)
            Spacer(minLength: 2)
            Text(value).bold().monospacedDigit()
        }
        .font(.system(size: 14))
        .lineLimit(1)
        .minimumScaleFactor(0.8)
        .accessibilityElement(children: .combine)
    }

    private func header(_ text: String) -> some View {
        Text(text).font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary).lineLimit(1)
    }

    /// Alleen als ophalen mislukt: van hoe laat de getoonde cijfers zijn.
    private func staleMark(_ s: LiveSnapshot) -> some View {
        HStack(spacing: 3) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.yellow)
            Text(s.updated, style: .time).foregroundStyle(.secondary)
        }
        .font(.system(size: 12))
        .lineLimit(1)
        .accessibilityElement(children: .combine)
        .accessibilityLabel(Text("Geen verbinding, cijfers van \(s.updated, style: .time)"))
    }

    /// Bewaarde cijfers kunnen van een eerdere dag zijn; noem ze dan geen "Vandaag".
    private func dayName(_ s: LiveSnapshot) -> String {
        if Calendar.current.isDate(s.updated, inSameDayAs: entry.date) { return "Vandaag" }
        return s.updated.formatted(.dateTime.day().month(.abbreviated).locale(Locale(identifier: "nl_NL")))
    }
}

struct WattwijsWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "WattwijsLive", provider: LiveProvider()) { entry in
            LiveWidgetView(entry: entry)
        }
        .configurationDisplayName(AppConfig.displayName)
        .description("Hoeveel stroom er vandaag is opgewekt en verbruikt.")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

@main
struct WattwijsWidgets: WidgetBundle {
    var body: some Widget {
        WattwijsWidget()
    }
}

extension UIColor {
    static let widgetBackground = UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0x1B / 255, green: 0x23 / 255, blue: 0x26 / 255, alpha: 1)
            : UIColor.white
    }
}

/// Zelfde kleuren als in de webapp (--sun, --house en --batt in style.css).
extension Color {
    static let widgetSun = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 0xC0 / 255, green: 0x84 / 255, blue: 0, alpha: 1)
        : UIColor(red: 0xC9 / 255, green: 0x8A / 255, blue: 0, alpha: 1) })
    static let widgetHouse = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 0x86 / 255, green: 0x70 / 255, blue: 0xDE / 255, alpha: 1)
        : UIColor(red: 0x6A / 255, green: 0x4F / 255, blue: 0xC8 / 255, alpha: 1) })
    static let widgetBattery = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 0x2F / 255, green: 0x9A / 255, blue: 0x6B / 255, alpha: 1)
        : UIColor(red: 0x2E / 255, green: 0x8B / 255, blue: 0x62 / 255, alpha: 1) })
}
