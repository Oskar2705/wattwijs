import Foundation

/// Instellingen die bij het bouwen worden ingevuld (zie Config.xcconfig en Local.xcconfig).
enum AppConfig {
    /// Adres van de Wattwijs-server, bijvoorbeeld https://stroomnetfeith.oshark.nl
    static var baseURL: URL {
        let raw = (Bundle.main.object(forInfoDictionaryKey: "FeithBaseURL") as? String) ?? ""
        return URL(string: raw.trimmingCharacters(in: .whitespaces)) ?? URL(string: "https://wattwijs.invalid")!
    }

    static var displayName: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String) ?? "Wattwijs"
    }
}
