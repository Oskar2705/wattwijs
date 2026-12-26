import WebKit

/// Laat de webweergave naar een plek in de app gaan, ook als die er nog niet is (app gestart via een melding).
final class Navigator {
    static let shared = Navigator()

    weak var webView: WKWebView?
    private(set) var pending: URL?

    func open(path: String) {
        guard let url = URL(string: path, relativeTo: AppConfig.baseURL)?.absoluteURL else { return }
        if let webView {
            webView.load(URLRequest(url: url))
        } else {
            pending = url
        }
    }

    /// De eerste pagina: een plek uit een melding, of anders de startpagina.
    func takeStartURL() -> URL {
        defer { pending = nil }
        return pending ?? AppConfig.baseURL
    }
}
