import UIKit

/// Shown over the page when it cannot be reached.
final class OfflineView: UIView {
    var onRetry: (() -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .systemBackground

        var content = UIContentUnavailableConfiguration.empty()
        content.image = UIImage(systemName: "wifi.slash")
        content.text = "Can't reach MedPally"
        content.secondaryText = "Check your connection and try again."
        content.button = .borderedProminent()
        content.button.title = "Try again"
        // The tint is pale in dark mode, where white text would be lost on it.
        content.button.baseForegroundColor = .systemBackground
        content.buttonProperties.primaryAction = UIAction { [weak self] _ in self?.onRetry?() }

        let message = UIContentUnavailableView(configuration: content)
        message.translatesAutoresizingMaskIntoConstraints = false
        addSubview(message)
        NSLayoutConstraint.activate([
            message.topAnchor.constraint(equalTo: topAnchor),
            message.bottomAnchor.constraint(equalTo: bottomAnchor),
            message.leadingAnchor.constraint(equalTo: leadingAnchor),
            message.trailingAnchor.constraint(equalTo: trailingAnchor),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("Created in code only")
    }
}
