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
        VStack(alignment: .leading, spacing: 4) {
            Label(Fmt.power(s.solarW), systemImage: "sun.max.fill")
                .font(.title3.bold())
                .foregroundStyle(.orange)
            row("house.fill", "Huis", Fmt.power(s.houseW))
            row("eurosign.circle", "Stroom", Fmt.cents(s.priceNow))
            if s.roomTemp != nil { row("thermometer.medium", "Kamer", Fmt.temp(s.roomTemp)) }
            Spacer(minLength: 0)
            footer(s)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func medium(_ s: LiveSnapshot) -> some View {
        HStack(alignment: .top, spacing: 16) {
            VStack(alignment: .leading, spacing: 5) {
                Label(Fmt.power(s.solarW), systemImage: "sun.max.fill")
                    .font(.title2.bold())
                    .foregroundStyle(.orange)
                row("house.fill", "Huis", Fmt.power(s.houseW))
                row(gridIcon(s), gridLabel(s), Fmt.power(s.gridW))
                row("heat.waves", "Warmtepomp", Fmt.power(s.heatpumpW))
                Spacer(minLength: 0)
                footer(s)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .leading, spacing: 5) {
                row("thermometer.medium", "Kamer", Fmt.temp(s.roomTemp))
                if s.roomTarget != nil { row("target", "Ingesteld", Fmt.temp(s.roomTarget)) }
                row("eurosign.circle", "Stroom nu", Fmt.cents(s.priceNow))
                if let level = s.priceLevel { row("tag", "Prijs", level) }
                row("sun.horizon", "Vandaag", Fmt.kwh(s.todaySolarWh))
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func row(_ icon: String, _ label: String, _ value: String) -> some View {
        HStack(spacing: 4) {
            Image(systemName: icon).frame(width: 16).foregroundStyle(.secondary)
            Text(label).foregroundStyle(.secondary)
            Spacer(minLength: 2)
            Text(value).bold().monospacedDigit()
        }
        .font(.caption)
        .lineLimit(1)
        .minimumScaleFactor(0.8)
    }

    private func footer(_ s: LiveSnapshot) -> some View {
        HStack(spacing: 3) {
            if entry.stale { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.yellow) }
            Text(s.updated, style: .time)
        }
        .font(.caption2)
        .foregroundStyle(.secondary)
    }

    private func gridIcon(_ s: LiveSnapshot) -> String {
        (s.gridW ?? 0) < 0 ? "arrow.up.right.circle" : "arrow.down.left.circle"
    }

    private func gridLabel(_ s: LiveSnapshot) -> String {
        (s.gridW ?? 0) < 0 ? "Terug" : "Net"
    }
}

struct WattwijsWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "WattwijsLive", provider: LiveProvider()) { entry in
            LiveWidgetView(entry: entry)
        }
        .configurationDisplayName(AppConfig.displayName)
        .description("Zonnepanelen, verbruik, stroomprijs en de temperatuur in huis.")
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
