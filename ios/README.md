# MedPally for iPhone

A native tab bar, notifications and offline screen around app.medpally.com.
Website changes appear in the app as soon as they are deployed; only changes in
this folder need a new build.

## First release

1. Xcode > Settings > Accounts: sign in with the Marlo Solutions Apple account.
2. Create `ios/Signing.local.xcconfig` (ignored by git) containing
   `DEVELOPMENT_TEAM = <the Marlo Solutions team ID>`.
3. In App Store Connect, add a new iOS app named MedPally with the bundle ID
   `com.medpally.app`. The bundle ID can never change after the first upload.
4. Run `ios/release.sh`.
5. In App Store Connect > TestFlight, make an **internal** testing group with
   only yourself in it. Internal builds skip Apple's review. Builds from the
   script are marked internal-only, so they cannot be shared outside the team.

## Notifications

Create a key with Apple Push Notifications service enabled (Apple Developer >
Certificates, Identifiers & Profiles > Keys). Apple lets you download the `.p8`
file once. Never commit it: this repository is public.

Set `APNS_KEY`, `APNS_KEY_ID` and `APNS_TEAM_ID` in `deploy/oracle/.env` on the
server, and as GitHub Actions secrets for the fallback. This prints a key file
in the one-line form `APNS_KEY` needs:

```bash
awk '{printf "%s\\n", $0}' AuthKey_XXXXXXXXXX.p8
```

Then install the Monday timer on the server:

```bash
sudo cp /opt/medpally/deploy/oracle/medpally-weekly-featured.* /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now medpally-weekly-featured.timer
```

`manage.py send_featured_notifications --dry-run` shows what would be sent.

## Signing in

Apple and Google are signed in to natively (`SignIn.swift`), and the server
checks the token each one signs (`apps/accounts/app_sign_in.py`).

- **Apple** needs "Sign in with Apple" ticked for `com.medpally.app` under
  Identifiers. It needs no key.
- **Google** needs an OAuth client of type **iOS** for `com.medpally.app`, in the
  same Google Cloud project as the website's. Put its client ID (not a secret)
  in `GOOGLE_IOS_CLIENT_ID` on the server. The button appears without a new
  build.

## Later releases

Run `ios/release.sh` at least every 12 weeks: TestFlight builds stop opening
after 90 days, which is slightly less than three months. Raise
`MARKETING_VERSION` in the Xcode project when something has changed.

## Trying it against a local server

```bash
xcrun simctl spawn booted defaults write com.medpally.app BaseURL http://localhost:8000
```

Only Debug builds read this. Use `defaults delete` to go back to the live site.
