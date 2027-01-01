import Foundation

/// The MedPally website this app shows.
enum Site {
    static let feedPath = "/feed/"

    static let baseURL: URL = {
        #if DEBUG
        // Point a simulator at a local server with:
        // xcrun simctl spawn booted defaults write com.medpally.app BaseURL http://localhost:8010
        if let override = UserDefaults.standard.string(forKey: "BaseURL"),
           let url = URL(string: override) {
            return url
        }
        #endif
        return URL(string: "https://app.medpally.com")!
    }()

    /// A page of the site, or the feed if the path leads anywhere else.
    static func url(path: String) -> URL {
        guard let url = URL(string: path, relativeTo: baseURL)?.absoluteURL, contains(url) else {
            return baseURL.appending(path: feedPath)
        }
        return url
    }

    static func contains(_ url: URL) -> Bool {
        url.scheme == baseURL.scheme && url.host() == baseURL.host() && url.port == baseURL.port
    }
}
