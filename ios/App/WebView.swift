import SwiftUI
import WebKit

/// De webapp van de server, in een eigen venster zonder browserbalken.
struct WebView: UIViewRepresentable {
    @Binding var failed: Bool
    let reloadToken: Int

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> WKWebView {
        let contents = WKUserContentController()
        contents.addUserScript(WKUserScript(source: PushManager.shared.bootstrapScript,
                                            injectionTime: .atDocumentStart, forMainFrameOnly: true))
        contents.add(context.coordinator, name: "feith")

        let config = WKWebViewConfiguration()
        config.userContentController = contents
        config.websiteDataStore = .default()
        config.applicationNameForUserAgent = "WattwijsApp/1.0"

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.isOpaque = false
        webView.backgroundColor = .appBackground
        webView.scrollView.backgroundColor = .appBackground

        let refresh = UIRefreshControl()
        refresh.addTarget(context.coordinator, action: #selector(Coordinator.pulledToRefresh(_:)), for: .valueChanged)
        webView.scrollView.refreshControl = refresh

        context.coordinator.webView = webView
        PushManager.shared.webView = webView
        Navigator.shared.webView = webView
        webView.load(URLRequest(url: Navigator.shared.takeStartURL()))
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.lastReload != reloadToken {
            context.coordinator.lastReload = reloadToken
            if webView.backForwardList.currentItem == nil {   // nog nooit een pagina geladen, dus niets te herladen
                webView.load(URLRequest(url: AppConfig.baseURL))
            } else {
                webView.reload()
            }
        }
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        var parent: WebView
        weak var webView: WKWebView?
        var lastReload: Int

        init(_ parent: WebView) {
            self.parent = parent
            self.lastReload = parent.reloadToken
        }

        @objc func pulledToRefresh(_ control: UIRefreshControl) {
            webView?.reload()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { control.endRefreshing() }
        }

        // Berichten van de webpagina (meldingen aan- of uitzetten).
        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
            switch action {
            case "enablePush": PushManager.shared.enable()
            case "disablePush": PushManager.shared.disable()
            default: break
            }
        }

        // Eigen pagina's in de app; andere websites, mail en downloads in Safari of de juiste app.
        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let url = action.request.url else { return decisionHandler(.allow) }
            let scheme = url.scheme?.lowercased() ?? ""
            let web = scheme == "http" || scheme == "https"
            let mainFrame = action.targetFrame?.isMainFrame ?? true
            let ownSite = url.host == AppConfig.baseURL.host
            if (!web && scheme != "about" && scheme != "blob" && scheme != "data")
                || (web && mainFrame && !ownSite)
                || url.path.hasSuffix(".csv") {
                UIApplication.shared.open(url)
                return decisionHandler(.cancel)
            }
            decisionHandler(.allow)
        }

        // Draait de server even niet (bijvoorbeeld tijdens een update), dan geeft de proxy ervoor een kale foutpagina.
        // Laat dan het eigen scherm zien, dat het vanzelf opnieuw probeert.
        func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            let status = (response.response as? HTTPURLResponse)?.statusCode ?? 200
            guard response.isForMainFrame && status >= 500 else { return decisionHandler(.allow) }
            decisionHandler(.cancel)
            parent.failed = true
        }

        // target="_blank" (bijvoorbeeld inloggen bij tado): in Safari openen.
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let url = action.request.url { UIApplication.shared.open(url) }
            return nil
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            parent.failed = false
            PushManager.shared.syncPage()
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            fail(error)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            fail(error)
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            webView.reload()
        }

        private func fail(_ error: Error) {
            let code = (error as NSError).code
            if code == NSURLErrorCancelled || code == 102 /* frame load interrupted */ { return }
            parent.failed = true
        }

        // alert() en confirm() van de webpagina als gewone iOS-meldingen.
        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
            if !present(alert, from: webView) { completionHandler() }
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "Annuleer", style: .cancel) { _ in completionHandler(false) })
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler(true) })
            if !present(alert, from: webView) { completionHandler(false) }
        }

        /// Toont de melding boven op wat er nu te zien is; false als dat niet kan.
        private func present(_ alert: UIAlertController, from webView: WKWebView) -> Bool {
            guard var top = webView.window?.rootViewController else { return false }
            while let next = top.presentedViewController { top = next }
            top.present(alert, animated: true)
            return true
        }
    }
}

extension UIColor {
    /// Zelfde achtergrond als de webapp (licht en donker).
    static let appBackground = UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0x12 / 255, green: 0x19 / 255, blue: 0x1B / 255, alpha: 1)
            : UIColor(red: 0xED / 255, green: 0xF1 / 255, blue: 0xEE / 255, alpha: 1)
    }
}
