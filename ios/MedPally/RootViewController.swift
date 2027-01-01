import UIKit

/// The site in a web view, under a native tab bar.
///
/// There is one web view rather than one per tab: the site keeps each tab's
/// place itself, and a paper saved in one tab shows as saved in the others.
final class RootViewController: UIViewController, UITabBarDelegate {
    private struct Tab {
        let path: String
        let title: String
        let icon: String
    }

    private static let tabs = [
        Tab(path: "/feed/", title: "Feed", icon: "doc.text"),
        Tab(path: "/feed/read-later/", title: "Saved", icon: "bookmark"),
        Tab(path: "/feed/search/", title: "Search", icon: "magnifyingglass"),
        Tab(path: "/account/", title: "Account", icon: "person"),
    ]

    private let web = WebViewController()
    private let tabBar = UITabBar()
    private let haptics = UISelectionFeedbackGenerator()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground

        addChild(web)
        web.view.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(web.view)
        web.didMove(toParent: self)

        tabBar.items = Self.tabs.enumerated().map { index, tab in
            UITabBarItem(
                title: tab.title,
                image: UIImage(systemName: tab.icon),
                tag: index
            )
        }
        tabBar.delegate = self
        tabBar.isHidden = true
        tabBar.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(tabBar)

        NSLayoutConstraint.activate([
            web.view.topAnchor.constraint(equalTo: view.topAnchor),
            web.view.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            web.view.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            web.view.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            tabBar.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            tabBar.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            tabBar.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])

        web.onScreenChange = { [weak self] screen in self?.show(screen) }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        // The page reads this as env(safe-area-inset-bottom), so its last row
        // and anything pinned to the bottom clear the tab bar.
        let covered = tabBar.isHidden ? 0 : tabBar.frame.height - view.safeAreaInsets.bottom
        let inset = max(0, covered)
        if web.additionalSafeAreaInsets.bottom != inset {
            web.additionalSafeAreaInsets.bottom = inset
        }
    }

    private func show(_ screen: WebViewController.Screen) {
        view.window?.overrideUserInterfaceStyle = screen.appearance
        // Gone at once, since a sheet may be rising over it, but back gently.
        if screen.tab.isEmpty {
            tabBar.isHidden = true
        } else if tabBar.isHidden {
            UIView.transition(with: tabBar, duration: 0.2, options: .transitionCrossDissolve) {
                self.tabBar.isHidden = false
            }
        }
        tabBar.selectedItem = Self.tabs.firstIndex { $0.path == screen.tab }
            .flatMap { tabBar.items?[$0] }
        view.setNeedsLayout()
    }

    func tabBar(_ tabBar: UITabBar, didSelect item: UITabBarItem) {
        haptics.selectionChanged()
        web.openTab(path: Self.tabs[item.tag].path)
    }

    func open(path: String) {
        web.open(path: path)
    }

    func didEnterBackground() {
        web.didEnterBackground()
    }

    func willEnterForeground() {
        web.willEnterForeground()
    }
}
