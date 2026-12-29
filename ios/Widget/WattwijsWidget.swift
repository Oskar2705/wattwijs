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
        // Met een batterij staan er links drie regels met het cijfer ernaast; die hebben meer breedte nodig.
        let battery = s.hasBattery == true
        return GeometryReader { geo in
            // De letters groeien en krimpen mee met de breedte, zodat alle regels even groot blijven en niets
            // wordt afgekapt. 306 is de breedte binnen de marges op een iPhone van 6,1 inch.
            let scale = min(max(geo.size.width / 306, 0.5), 1.08)
            HStack(spacing: 16) {
                Group {
                    if battery { todayWithBattery(s, scale) } else { today(s) }
                }
                .frame(width: max((geo.size.width - 33) * (battery ? 0.565 : 0.5), 0))
                Rectangle().fill(Color.primary.opacity(0.12)).frame(width: 1)
                current(s, (battery ? 13 : 14) * scale)
            }
        }
    }

    private func current(_ s: LiveSnapshot, _ size: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            header(entry.stale ? "Laatste stand" : "Nu")
            Spacer(minLength: 2)
            row("sun.max.fill", .widgetSun, "Zon", Fmt.power(s.solarW), size)
            Spacer(minLength: 2)
            row("house.fill", .widgetHouse, "Huis", Fmt.power(s.houseW), size)
            Spacer(minLength: 2)
            row("eurosign.circle", .primary, "Stroom", Fmt.cents(s.priceNow), size)
            Spacer(minLength: 2)
            row("thermometer.medium", .primary, "Kamer", Fmt.temp(s.roomTemp), size)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Opgewekt, verbruikt en hoe vol de batterij is. De groene balk is vol bij 100%.
    private func todayWithBattery(_ s: LiveSnapshot, _ scale: CGFloat) -> some View {
        let top = max(s.todaySolarWh ?? 0, s.todayHouseWh ?? 0)
        return VStack(alignment: .leading, spacing: 0) {
            todayHeader(s)
            Spacer(minLength: 2)
            line("sun.max.fill", .widgetSun, "Opgewekt", Fmt.kwhNumber(s.todaySolarWh),
                 s.todaySolarWh == nil ? nil : "kWh", part(s.todaySolarWh, top), scale)
            Spacer(minLength: 2)
            line("house.fill", .widgetHouse, "Verbruikt", Fmt.kwhNumber(s.todayHouseWh),
                 s.todayHouseWh == nil ? nil : "kWh", part(s.todayHouseWh, top), scale)
            Spacer(minLength: 2)
            batteryLine(s, scale)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func batteryLine(_ s: LiveSnapshot, _ scale: CGFloat) -> some View {
        // Zelfde grens als in de webapp. Bij oude cijfers weten we niet wat de batterij nu doet.
        let power = entry.stale ? 0 : (s.batteryW ?? 0)
        let charging = power > 25
        // Het teken ervoor zegt al dat het om de batterij gaat; zo past het vermogen erbij.
        let label = charging ? "Laadt \(Fmt.power(power))" : power < -25 ? "Levert \(Fmt.power(power))" : "Batterij"
        let step = Int(((s.batterySoc ?? 0) / 25).rounded()) * 25
        return line(charging ? "bolt.fill" : "battery.\(min(max(step, 0), 100))", .widgetBattery, label,
                    Fmt.percent(s.batterySoc), nil, part(s.batterySoc, 100), scale, upright: !charging)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Text("\(label == "Batterij" ? label : "Batterij, \(label)"), \(Fmt.percent(s.batterySoc)) vol"))
    }

    private func line(_ icon: String, _ color: Color, _ label: String, _ value: String, _ unit: String?,
                      _ part: Double, _ scale: CGFloat, upright: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 0) {
                symbol(icon, color, upright: upright)
                Text(label).foregroundStyle(.secondary).padding(.leading, 4)
                Spacer(minLength: 4)
                HStack(alignment: .firstTextBaseline, spacing: 3) {
                    Text(value).font(.system(size: 17 * scale, weight: .bold)).monospacedDigit()
                    if let unit { Text(unit).font(.system(size: 12 * scale, weight: .semibold)).foregroundStyle(.secondary) }
                }
                .layoutPriority(1)
            }
            .font(.system(size: 13 * scale))
            bar(part, color)
        }
        .lineLimit(1)
        .minimumScaleFactor(0.7)
        .accessibilityElement(children: .combine)
    }

    private func part(_ value: Double?, _ top: Double) -> Double {
        top > 0 ? min(max(value ?? 0, 0) / top, 1) : 0
    }

    /// Opgewekt en verbruikt vandaag. De langste balk is vol, de andere staat in verhouding.
    private func today(_ s: LiveSnapshot) -> some View {
        let top = max(s.todaySolarWh ?? 0, s.todayHouseWh ?? 0)
        // Op kleine iPhones (SE) is de widget lager: dan een kleiner cijfer in plaats van afgesneden tekst.
        return ViewThatFits(in: .vertical) {
            ForEach([24, 21, 18] as [CGFloat], id: \.self) { size in
                VStack(alignment: .leading, spacing: 0) {
                    todayHeader(s)
                    Spacer(minLength: 2)
                    total("sun.max.fill", .widgetSun, "Opgewekt", s.todaySolarWh, top, size)
                    Spacer(minLength: 2)
                    total("house.fill", .widgetHouse, "Verbruikt", s.todayHouseWh, top, size)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func todayHeader(_ s: LiveSnapshot) -> some View {
        HStack(spacing: 4) {
            header(dayName(s))
            Spacer(minLength: 2)
            if entry.stale { staleMark(s) }
        }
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
            bar(part(wh, top), color).padding(.top, 2)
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

    private func row(_ icon: String, _ color: Color, _ label: String, _ value: String,
                     _ size: CGFloat) -> some View {
        HStack(spacing: 0) {
            symbol(icon, color)
            Text(label).foregroundStyle(.secondary).padding(.leading, 4)
            Spacer(minLength: 4)
            Text(value).bold().monospacedDigit().layoutPriority(1)
        }
        .font(.system(size: size))
        .lineLimit(1)
        .minimumScaleFactor(0.7)
        .accessibilityElement(children: .combine)
    }

    /// Een liggende batterij is breder dan de andere tekens; rechtop past hij, net als in de webapp.
    private func symbol(_ icon: String, _ color: Color, upright: Bool = false) -> some View {
        Image(systemName: icon).foregroundStyle(color)
            .rotationEffect(.degrees(upright ? -90 : 0)).frame(width: 17, height: 17)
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
