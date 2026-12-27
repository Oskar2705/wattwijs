import SwiftUI

struct ContentView: View {
    @State private var failed = false
    @State private var reloadToken = 0
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        ZStack {
            Color(uiColor: .appBackground).ignoresSafeArea()
            WebView(failed: $failed, reloadToken: reloadToken)
            if failed {
                OfflineView {
                    failed = false
                    reloadToken += 1
                }
                // Vanzelf opnieuw proberen, bijvoorbeeld als Tailscale net is aangezet. Dit scherm blijft
                // staan tot het lukt (WebView zet failed dan uit).
                // Met id: anders houdt de lus de scenePhase van bij het starten vast, en die is dan vaak nog niet actief.
                .task(id: scenePhase) {
                    guard scenePhase == .active else { return }
                    while true {
                        do { try await Task.sleep(for: .seconds(10)) } catch { return }
                        reloadToken += 1
                    }
                }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active && failed { reloadToken += 1 }
        }
    }
}

/// Als de server niet bereikbaar is, meestal omdat Tailscale uit staat.
struct OfflineView: View {
    let retry: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "wifi.exclamationmark")
                .font(.system(size: 44))
                .foregroundStyle(.secondary)
            Text("\(AppConfig.displayName) is niet bereikbaar")
                .font(.title3.bold())
                .multilineTextAlignment(.center)
            Text("Controleer of Tailscale aan staat en of je internet hebt.")
                .multilineTextAlignment(.center)
                .foregroundStyle(.secondary)
            Button("Opnieuw proberen", action: retry)
                .buttonStyle(.borderedProminent)
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(uiColor: .appBackground))
    }
}
