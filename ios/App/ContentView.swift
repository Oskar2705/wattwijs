import SwiftUI

struct ContentView: View {
    @State private var failed = false
    @State private var reloadToken = 0

    var body: some View {
        ZStack {
            Color(uiColor: .appBackground).ignoresSafeArea()
            WebView(failed: $failed, reloadToken: reloadToken)
            if failed {
                OfflineView {
                    failed = false
                    reloadToken += 1
                }
            }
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
