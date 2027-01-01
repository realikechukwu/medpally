import UIKit
import UserNotifications

/// Permission, the device token, and taps on notifications.
@MainActor
final class PushNotifications: NSObject, UNUserNotificationCenterDelegate {
    static let shared = PushNotifications()

    /// Xcode builds and TestFlight builds are reached through different Apple servers.
    static var environment: String {
        #if DEBUG
        "sandbox"
        #else
        "production"
        #endif
    }

    var onOpen: ((String) -> Void)?
    var onToken: (() -> Void)?
    var token: String? {
        didSet { if token != nil { onToken?() } }
    }

    /// Asks the first time only; after that iOS answers without a prompt.
    func requestPermission() async {
        let granted = try? await UNUserNotificationCenter.current()
            .requestAuthorization(options: [.alert, .sound])
        if granted == true {
            UIApplication.shared.registerForRemoteNotifications()
        }
    }

    /// The reader switched notifications on in Account. If they refused iOS's
    /// prompt earlier it will not appear again, so take them to Settings.
    func turnOn() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        if settings.authorizationStatus == .denied {
            if let url = URL(string: UIApplication.openNotificationSettingsURLString) {
                await UIApplication.shared.open(url)
            }
        } else {
            await requestPermission()
        }
    }

    static func path(in notification: UNNotification) -> String {
        notification.request.content.userInfo["path"] as? String ?? Site.feedPath
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        onOpen?(Self.path(in: response.notification))
    }
}
