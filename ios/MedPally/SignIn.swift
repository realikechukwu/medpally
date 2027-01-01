import AuthenticationServices
import CryptoKit
import UIKit

/// Apple's and Google's own sign-in sheets.
///
/// Both end with a signed token saying who the reader is. The page sends it to
/// the server, which checks it and signs the web view in.
@MainActor
final class SignIn: NSObject {
    struct Identity {
        let idToken: String
        /// Apple gives this the first time only, and Google puts it in the token.
        var name = ""
    }

    enum Failure: Error {
        case cancelled
        case unexpectedAnswer
    }

    private weak var window: UIWindow?
    private var appleAnswer: CheckedContinuation<Identity, Error>?
    private var googleSession: ASWebAuthenticationSession?

    init(window: UIWindow?) {
        self.window = window
    }

    // MARK: Apple

    func apple(nonce: String) async throws -> Identity {
        let request = ASAuthorizationAppleIDProvider().createRequest()
        request.requestedScopes = [.fullName, .email]
        request.nonce = nonce
        let controller = ASAuthorizationController(authorizationRequests: [request])
        controller.delegate = self
        controller.presentationContextProvider = self
        return try await withCheckedThrowingContinuation { continuation in
            appleAnswer = continuation
            controller.performRequests()
        }
    }

    // MARK: Google

    /// Google's sign-in for installed apps: a code from its page in a secure
    /// system window, swapped for a token using a secret made up for this run.
    func google(clientID: String, nonce: String) async throws -> Identity {
        let suffix = ".apps.googleusercontent.com"
        guard clientID.hasSuffix(suffix) else { throw Failure.unexpectedAnswer }
        let scheme = "com.googleusercontent.apps." + clientID.dropLast(suffix.count)
        let redirect = scheme + ":/oauth2redirect"
        let verifier = Self.randomString()
        let state = Self.randomString()

        var page = URLComponents(string: "https://accounts.google.com/o/oauth2/v2/auth")!
        page.queryItems = [
            .init(name: "client_id", value: clientID),
            .init(name: "redirect_uri", value: redirect),
            .init(name: "response_type", value: "code"),
            .init(name: "scope", value: "openid email profile"),
            .init(name: "state", value: state),
            .init(name: "nonce", value: nonce),
            .init(name: "code_challenge", value: Self.base64URL(SHA256.hash(data: Data(verifier.utf8)))),
            .init(name: "code_challenge_method", value: "S256"),
        ]
        let answer = try await openGoogle(page.url!, scheme: scheme)
        let items = URLComponents(url: answer, resolvingAgainstBaseURL: false)?.queryItems ?? []
        func value(_ name: String) -> String? { items.first { $0.name == name }?.value }
        if value("error") == "access_denied" { throw Failure.cancelled }
        guard value("state") == state, let code = value("code") else {
            throw Failure.unexpectedAnswer
        }

        var form = URLComponents()
        form.queryItems = [
            .init(name: "client_id", value: clientID),
            .init(name: "code", value: code),
            .init(name: "code_verifier", value: verifier),
            .init(name: "grant_type", value: "authorization_code"),
            .init(name: "redirect_uri", value: redirect),
        ]
        var request = URLRequest(url: URL(string: "https://oauth2.googleapis.com/token")!)
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        // A plus sign would be read as a space in a form.
        request.httpBody = form.percentEncodedQuery?
            .replacingOccurrences(of: "+", with: "%2B").data(using: .utf8)
        let (data, _) = try await URLSession.shared.data(for: request)
        struct Tokens: Decodable { let id_token: String }
        return Identity(idToken: try JSONDecoder().decode(Tokens.self, from: data).id_token)
    }

    private func openGoogle(_ url: URL, scheme: String) async throws -> URL {
        defer { googleSession = nil }
        return try await withCheckedThrowingContinuation { continuation in
            let session = ASWebAuthenticationSession(url: url, callbackURLScheme: scheme) { answer, error in
                if let answer {
                    continuation.resume(returning: answer)
                } else if (error as? ASWebAuthenticationSessionError)?.code == .canceledLogin {
                    continuation.resume(throwing: Failure.cancelled)
                } else {
                    continuation.resume(throwing: error ?? Failure.unexpectedAnswer)
                }
            }
            session.presentationContextProvider = self
            googleSession = session
            // When it cannot start it also calls back with the reason.
            session.start()
        }
    }

    private static func randomString() -> String {
        base64URL(SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) })
    }

    private static func base64URL(_ bytes: some Sequence<UInt8>) -> String {
        Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}

extension SignIn: ASAuthorizationControllerDelegate {
    func authorizationController(
        controller: ASAuthorizationController,
        didCompleteWithAuthorization authorization: ASAuthorization
    ) {
        defer { appleAnswer = nil }
        guard let credential = authorization.credential as? ASAuthorizationAppleIDCredential,
              let token = credential.identityToken.flatMap({ String(data: $0, encoding: .utf8) })
        else {
            appleAnswer?.resume(throwing: Failure.unexpectedAnswer)
            return
        }
        let name = credential.fullName.map {
            PersonNameComponentsFormatter.localizedString(from: $0, style: .default)
        }
        appleAnswer?.resume(returning: Identity(idToken: token, name: name ?? ""))
    }

    func authorizationController(
        controller: ASAuthorizationController,
        didCompleteWithError error: Error
    ) {
        let isCancelled = (error as? ASAuthorizationError)?.code == .canceled
        appleAnswer?.resume(throwing: isCancelled ? Failure.cancelled : error)
        appleAnswer = nil
    }
}

extension SignIn: ASAuthorizationControllerPresentationContextProviding,
    ASWebAuthenticationPresentationContextProviding {
    func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        window ?? ASPresentationAnchor()
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        window ?? ASPresentationAnchor()
    }
}
