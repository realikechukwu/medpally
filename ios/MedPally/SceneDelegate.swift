import UIKit

final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    private let root = RootViewController()

    func scene(
        _ scene: UIScene,
        willConnectTo session: UISceneSession,
        options: UIScene.ConnectionOptions
    ) {
        guard let windowScene = scene as? UIWindowScene else { return }
        // Opened by tapping a notification: go straight to what it was about.
        if let response = options.notificationResponse {
            root.open(path: PushNotifications.path(in: response.notification))
        }
        PushNotifications.shared.onOpen = { [root] path in root.open(path: path) }

        let window = UIWindow(windowScene: windowScene)
        window.tintColor = UIColor(named: "Brand")
        window.rootViewController = root
        window.makeKeyAndVisible()
        self.window = window
    }

    func sceneDidEnterBackground(_ scene: UIScene) {
        root.didEnterBackground()
    }

    func sceneWillEnterForeground(_ scene: UIScene) {
        root.willEnterForeground()
    }
}
