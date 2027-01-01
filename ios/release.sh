#!/bin/sh
# Build MedPally and upload it to TestFlight.
#
#   ios/release.sh            build and upload
#   ios/release.sh --check    build and sign only, upload nothing
#
# Needs the Marlo Solutions account signed in under Xcode > Settings > Accounts
# and its team ID in ios/Signing.local.xcconfig.
set -eu
cd "$(dirname "$0")"

team=$(sed -n 's/^DEVELOPMENT_TEAM *= *\([A-Z0-9]\{10\}\).*/\1/p' Signing.local.xcconfig 2>/dev/null || true)
if [ -z "$team" ]; then
  echo "Put DEVELOPMENT_TEAM = <team ID> in ios/Signing.local.xcconfig first." >&2
  exit 1
fi

destination=upload
[ "${1:-}" = "--check" ] && destination=export

# TestFlight refuses a build number it has seen, so use the time.
build=$(date -u +%Y%m%d%H%M)
rm -rf build
mkdir build
cat > build/export.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>method</key><string>app-store-connect</string>
<key>destination</key><string>$destination</string>
<key>teamID</key><string>$team</string>
<key>signingStyle</key><string>automatic</string>
<key>testFlightInternalTestingOnly</key><true/>
</dict></plist>
PLIST

# Left unsigned here and signed for TestFlight in the export below. Archiving with the team
# would ask for a development profile, which needs an iPhone registered to it.
xcodebuild -quiet -project MedPally.xcodeproj -scheme MedPally \
  -destination 'generic/platform=iOS' -archivePath build/MedPally.xcarchive \
  CURRENT_PROJECT_VERSION="$build" CODE_SIGNING_ALLOWED=NO archive
# The export signs with whatever permissions the archived app carries, so give
# it those for notifications and Sign in with Apple.
codesign --force --sign - --entitlements MedPally/MedPally.entitlements \
  build/MedPally.xcarchive/Products/Applications/MedPally.app
xcodebuild -quiet -exportArchive -archivePath build/MedPally.xcarchive \
  -exportPath build/export -exportOptionsPlist build/export.plist -allowProvisioningUpdates

echo "Build $build is done ($destination). TestFlight builds stop working after 90 days."
