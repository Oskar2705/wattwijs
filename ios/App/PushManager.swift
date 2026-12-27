import UIKit
import UserNotifications
import WebKit

/// Regelt de meldingen via Apple (APNs) en vertelt de webpagina hoe het ervoor staat.
///
/// De webpagina ziet `window.feithNative = {platform, endpoint, permission}` en vraagt via
/// `webkit.messageHandlers.feith.postMessage({action: "enablePush" | "disablePush"})` om meldingen.
/// Het antwoord komt terug als het event "feith-native-push" met `{endpoint}` of `{error}`.
final class PushManager {
    static let shared = PushManager()

    weak var webView: WKWebView?
    private let endpointKey = "pushEndpoint"
    private(set) var permission = "default"
    private var waitingForPage = false

    var endpoint: String? { UserDefaults.standard.string(forKey: endpointKey) }

    /// Bij het starten en bij terugkomen in de app: toestemming bijwerken en het token vernieuwen.
    func refresh() {
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            let state: String
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral: state = "granted"
            case .denied: state = "denied"
            default: state = "default"
            }
            DispatchQueue.main.async {
                self.permission = state
                self.syncPage()
                // Apple kan het token wijzigen; daarom bij elke start opnieuw aanmelden als meldingen aan staan.
                if state == "granted" && self.endpoint != nil {
                    UIApplication.shared.registerForRemoteNotifications()
                }
            }
        }
    }

    func enable() {
        waitingForPage = true   // ook bij weigeren of een fout wacht de pagina op antwoord
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, error in
            DispatchQueue.main.async {
                if granted {
                    self.permission = "granted"
                    UIApplication.shared.registerForRemoteNotifications()
                } else {
                    self.permission = "denied"
                    self.answerPage(endpoint: nil,
                                    error: error?.localizedDescription ?? "Je hebt geen toestemming gegeven voor meldingen.")
                }
            }
        }
    }

    func disable() {
        UserDefaults.standard.removeObject(forKey: endpointKey)
        UIApplication.shared.unregisterForRemoteNotifications()
        syncPage()
    }

    func didRegister(token: Data) {
        let hex = token.map { String(format: "%02x", $0) }.joined()
        #if DEBUG
        let sandbox = true   // rechtstreeks vanuit Xcode: Apples testserver
        #else
        let sandbox = false  // TestFlight en App Store
        #endif
        var request = URLRequest(url: AppConfig.baseURL.appendingPathComponent("api/push/apns"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try? JSONSerialization.data(withJSONObject: [
            "token": hex, "sandbox": sandbox, "label": "\(AppConfig.displayName)-app",
        ])
        URLSession.shared.dataTask(with: request) { data, response, error in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200
            let body = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                if ok, let endpoint = body?["endpoint"] as? String {
                    UserDefaults.standard.set(endpoint, forKey: self.endpointKey)
                    self.answerPage(endpoint: endpoint, error: nil)
                } else {
                    let reason = (body?["detail"] as? String) ?? error?.localizedDescription
                        ?? "De server gaf geen antwoord. Staat Tailscale aan?"
                    self.answerPage(endpoint: nil, error: reason)
                }
            }
        }.resume()
    }

    func didFail(_ error: Error) {
        DispatchQueue.main.async { self.answerPage(endpoint: nil, error: error.localizedDescription) }
    }

    // MARK: - De webpagina op de hoogte houden

    /// Wordt vóór de pagina geladen, zodat de pagina meteen weet dat hij in de app draait.
    var bootstrapScript: String { "window.feithNative = \(stateJSON);" }

    func syncPage() {
        webView?.evaluateJavaScript("window.feithNative = Object.assign(window.feithNative || {}, \(stateJSON));")
    }

    private var stateJSON: String {
        let state: [String: Any] = ["platform": "ios", "endpoint": endpoint ?? NSNull(), "permission": permission]
        return Self.json(state)
    }

    /// Alleen als de pagina erom vroeg (knop "Meldingen aanzetten") krijgt hij een antwoord-event.
    private func answerPage(endpoint: String?, error: String?) {
        syncPage()
        guard waitingForPage else { return }
        waitingForPage = false
        var detail: [String: Any] = [:]
        if let endpoint { detail["endpoint"] = endpoint }
        if let error { detail["error"] = error }
        webView?.evaluateJavaScript(
            "window.dispatchEvent(new CustomEvent('feith-native-push', {detail: \(Self.json(detail))}));")
    }

    private static func json(_ object: [String: Any]) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: object),
              let text = String(data: data, encoding: .utf8) else { return "{}" }
        return text
    }
}
