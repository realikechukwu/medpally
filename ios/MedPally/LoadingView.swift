import UIKit

/// Covers the web view until its first page is ready, so the app never opens on a blank screen.
final class LoadingView: UIView {
    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(named: "LaunchBackground")

        let mark = UIImageView(image: UIImage(named: "LogoMark"))
        mark.contentMode = .scaleAspectFit
        let spinner = UIActivityIndicatorView(style: .medium)
        spinner.startAnimating()

        let stack = UIStackView(arrangedSubviews: [mark, spinner])
        stack.axis = .vertical
        stack.spacing = 24
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            mark.widthAnchor.constraint(equalToConstant: 72),
            mark.heightAnchor.constraint(equalToConstant: 72),
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
        isAccessibilityElement = true
        accessibilityLabel = "Loading"
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("Created in code only")
    }

    func dismiss() {
        guard superview != nil else { return }
        UIView.animate(withDuration: 0.2) {
            self.alpha = 0
        } completion: { _ in
            self.removeFromSuperview()
        }
    }
}
