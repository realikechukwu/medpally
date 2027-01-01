import SafariServices
import UIKit
import WebKit

final class WebViewController: UIViewController {
    struct Screen {
        /// The path of the tab on display, or empty for a page with no tabs.
        let tab: String
        let signedIn: Bool
        /// Chosen on the Account screen: light, dark or automatic.
        let appearance: UIUserInterfaceStyle
    }

    var onScreenChange: ((Screen) -> Void)?

    /// How long the app can be away before its papers are worth fetching again.
    private static let staleAfter: TimeInterval = 30 * 60

    private var webView: WKWebView!
    private let refresh = UIRefreshControl()
    private let offline = OfflineView()
    private let loading = LoadingView()
    private let haptics = UIImpactFeedbackGenerator(style: .light)

    private var requestedPath = Site.feedPath
    private var isPageReady = false
    private var isSignedIn = false
    private var isDeviceRegistered = false
    private var hasAskedForNotifications = false
    private var leftAt: Date?
    private var signIn: SignIn?

    override func loadView() {
        let configuration = WKWebViewConfiguration()
        // The site looks for this to leave out its own tab bar.
        let version = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0"
        configuration.applicationNameForUserAgent = "MedPallyApp/\(version)"
        // Through a proxy, because the web view would otherwise keep self alive.
        let proxy = MessageProxy(self)
        configuration.userContentController.add(proxy, name: "medpally")
        configuration.userContentController.addScriptMessageHandler(
            proxy, contentWorld: .page, name: "medpallySignIn"
        )

        webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        webView.allowsLinkPreview = false
        webView.isOpaque = false
        webView.backgroundColor = .systemBackground
        // The page lays itself out around the notch and tab bar.
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        #if DEBUG
        webView.isInspectable = true
        #endif
        view = webView
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        refresh.addTarget(self, action: #selector(reload), for: .valueChanged)
        webView.scrollView.refreshControl = refresh

        offline.isHidden = true
        offline.onRetry = { [weak self] in self?.reload() }
        for cover in [offline, loading] {
            cover.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(cover)
            NSLayoutConstraint.activate([
                cover.topAnchor.constraint(equalTo: view.topAnchor),
                cover.bottomAnchor.constraint(equalTo: view.bottomAnchor),
                cover.leadingAnchor.constraint(equalTo: view.leadingAnchor),
                cover.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            ])
        }

        PushNotifications.shared.onToken = { [weak self] in self?.registerDevice() }
        load(path: requestedPath)
    }

    override func viewSafeAreaInsetsDidChange() {
        super.viewSafeAreaInsetsDidChange()
        // Keeps the spinner below the notch, since the page starts behind it.
        refresh.bounds.origin.y = -view.safeAreaInsets.top
    }

    // MARK: Opening pages

    func open(path: String) {
        requestedPath = path
        guard isViewLoaded else { return }
        guard isPageReady, isSignedIn else {
            load(path: path)
            return
        }
        run("window.medpallyNative.openPath(path)", ["path": path])
    }

    func openTab(path: String) {
        guard isPageReady else {
            load(path: path)
            return
        }
        run("window.medpallyNative.openTab(path)", ["path": path])
    }

    private func load(path: String) {
        requestedPath = path
        webView.load(URLRequest(url: Site.url(path: path)))
    }

    @objc private func reload() {
        // After a failed first load the web view has no page to reload.
        if webView.url == nil || !isPageReady {
            load(path: requestedPath)
        } else {
            webView.reload()
        }
    }

    func didEnterBackground() {
        leftAt = .now
    }

    func willEnterForeground() {
        defer { leftAt = nil }
        guard let leftAt, Date.now.timeIntervalSince(leftAt) > Self.staleAfter else { return }
        // Only lists: a half-read paper or a half-filled form stays put.
        guard isSignedIn, webView.url?.path().hasPrefix(Site.feedPath) == true else { return }
        reload()
    }

    private func run(_ script: String, _ arguments: [String: Any]) {
        webView.callAsyncJavaScript(script, arguments: arguments, in: nil, in: .page) { _ in }
    }

    // MARK: Notifications

    private func registerDevice() {
        guard isSignedIn, !isDeviceRegistered, let token = PushNotifications.shared.token else {
            return
        }
        isDeviceRegistered = true
        webView.callAsyncJavaScript(
            "return await window.medpallyNative.registerDevice(token, environment)",
            arguments: ["token": token, "environment": PushNotifications.environment],
            in: nil,
            in: .page
        ) { [weak self] result in
            if case .success(let saved) = result, saved as? Bool == true { return }
            // Tried again on the next screen.
            self?.isDeviceRegistered = false
        }
    }

    // MARK: Messages from the page

    fileprivate func receive(_ message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              let url = message.frameInfo.request.url, Site.contains(url),
              let body = message.body as? [String: Any]
        else { return }

        switch body["type"] as? String {
        case "screen":
            let appearance: UIUserInterfaceStyle = switch body["appearance"] as? String {
            case "light": .light
            case "dark": .dark
            default: .unspecified
            }
            let screen = Screen(
                tab: body["tab"] as? String ?? "",
                signedIn: body["signedIn"] as? Bool ?? false,
                appearance: appearance
            )
            isSignedIn = screen.signedIn
            if !screen.signedIn { isDeviceRegistered = false }
            onScreenChange?(screen)
            // Asked once the reader is in and can see what it is for.
            if screen.signedIn, !screen.tab.isEmpty, !hasAskedForNotifications {
                hasAskedForNotifications = true
                Task { await PushNotifications.shared.requestPermission() }
            }
            registerDevice()
        case "haptic":
            haptics.impactOccurred()
        case "notifications":
            Task { await PushNotifications.shared.turnOn() }
        default:
            break
        }
    }

    /// Shows Apple's or Google's sheet and answers the page with the token, or
    /// with nothing when the reader closed it.
    fileprivate func signIn(_ message: WKScriptMessage) async -> (Any?, String?) {
        guard message.frameInfo.isMainFrame,
              let url = message.frameInfo.request.url, Site.contains(url),
              let body = message.body as? [String: Any],
              let nonce = body["nonce"] as? String, !nonce.isEmpty,
              signIn == nil
        else { return (nil, "Not allowed") }

        let signIn = SignIn(window: view.window)
        self.signIn = signIn
        defer { self.signIn = nil }
        do {
            let identity: SignIn.Identity
            switch body["provider"] as? String {
            case "apple":
                identity = try await signIn.apple(nonce: nonce)
            case "google":
                let clientID = body["clientID"] as? String ?? ""
                identity = try await signIn.google(clientID: clientID, nonce: nonce)
            default:
                return (nil, "Unknown provider")
            }
            return (["idToken": identity.idToken, "name": identity.name], nil)
        } catch SignIn.Failure.cancelled {
            return (NSNull(), nil)
        } catch {
            return (nil, error.localizedDescription)
        }
    }

    private func openOutside(_ url: URL) {
        if url.scheme == "https" || url.scheme == "http" {
            let safari = SFSafariViewController(url: url)
            safari.preferredControlTintColor = UIColor(named: "Brand")
            present(safari, animated: true)
        } else if url.scheme == "mailto" || url.scheme == "tel" {
            UIApplication.shared.open(url)
        }
    }

    private func finishLoading(failed: Bool) {
        refresh.endRefreshing()
        loading.dismiss()
        offline.isHidden = !failed
        isPageReady = !failed
    }
}

// MARK: - Navigation

extension WebViewController: WKNavigationDelegate, WKUIDelegate {
    func webView(
        _ webView: WKWebView,
        decidePolicyFor action: WKNavigationAction
    ) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        // Frames inside a page are the page's business.
        if let frame = action.targetFrame, !frame.isMainFrame { return .allow }
        if Site.contains(url) || url.scheme == "about" { return .allow }
        openOutside(url)
        return .cancel
    }

    /// Links that ask for a new tab, such as "Open on PubMed".
    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for action: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        // Other sites were already opened by decidePolicyFor.
        if let url = action.request.url, Site.contains(url) {
            webView.load(action.request)
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        finishLoading(failed: false)
    }

    func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        loadFailed(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        loadFailed(error)
    }

    private func loadFailed(_ error: Error) {
        let error = error as NSError
        // Replaced by a newer load, or handed to Safari: not a failure.
        let isCancelled = error.domain == NSURLErrorDomain && error.code == NSURLErrorCancelled
        let isHandedOver = error.domain == "WebKitErrorDomain" && error.code == 102
        if isCancelled || isHandedOver {
            refresh.endRefreshing()
            return
        }
        if let url = error.userInfo[NSURLErrorFailingURLErrorKey] as? URL, Site.contains(url) {
            requestedPath = url.path() + (url.query().map { "?\($0)" } ?? "")
        }
        finishLoading(failed: true)
    }

    /// iOS reclaims the page's memory when the app is away for long enough.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.reload()
    }
}

private final class MessageProxy: NSObject, WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private weak var target: WebViewController?

    init(_ target: WebViewController) {
        self.target = target
    }

    func userContentController(
        _ controller: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        target?.receive(message)
    }

    func userContentController(
        _ controller: WKUserContentController,
        didReceive message: WKScriptMessage
    ) async -> (Any?, String?) {
        await target?.signIn(message) ?? (nil, "Closed")
    }
}
