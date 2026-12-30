# Puts the Developer ID certificate of the owner into a keychain of this CI job, and tells the next
# steps its name: SIGN_IDENTITY, SIGN_KEYCHAIN and SIGN_MODE=team. The secrets come from the
# environment. It prints none of them.
set -euo pipefail
: "${CSC_LINK:?}" "${CSC_KEY_PASSWORD:?}" "${APPLE_TEAM_ID:?}"
keychain="$RUNNER_TEMP/signing.keychain-db"
keychain_password=$(uuidgen)
printf '%s' "$CSC_LINK" | base64 --decode > "$RUNNER_TEMP/cert.p12"
security create-keychain -p "$keychain_password" "$keychain"
security set-keychain-settings -lut 21600 "$keychain"
security unlock-keychain -p "$keychain_password" "$keychain"
security import "$RUNNER_TEMP/cert.p12" -k "$keychain" -P "$CSC_KEY_PASSWORD" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple: -s -k "$keychain_password" "$keychain" > /dev/null
# shellcheck disable=SC2046
security list-keychains -d user -s "$keychain" $(security list-keychains -d user | tr -d '"')
rm -f "$RUNNER_TEMP/cert.p12"
identity=$(security find-identity -v -p codesigning "$keychain" |
  sed -n "s/.*\"\(Developer ID Application: .*($APPLE_TEAM_ID)\)\"/\1/p" | head -1)
[ -n "$identity" ] || { echo "::error::no Developer ID Application identity of the team in the certificate"; exit 1; }
{
  echo "SIGN_IDENTITY=$identity"
  echo "SIGN_KEYCHAIN=$keychain"
  echo "SIGN_MODE=team"
} >> "$GITHUB_ENV"
