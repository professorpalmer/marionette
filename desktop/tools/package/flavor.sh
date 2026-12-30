# The two flavors of the packages (sourced by mac.sh, linux.sh and windows.sh). The program is the
# same in both. MARIONETTE_FLAVOR selects one:
#
# - rune (default): "Marionette Rune", beside an installed Marionette, for tests.
# - ship: "Marionette". It takes the place of the Electron app, so it has its name, its id and its
#   file names. The updater of the Electron app then installs it (docs/switch.md).
case "${MARIONETTE_FLAVOR:-rune}" in
  rune) APP_NAME="Marionette Rune" BUNDLE_ID=gg.puppetmaster.marionette-rune ;;
  ship) APP_NAME="Marionette" BUNDLE_ID=com.marionette.app ;;
  *) echo "MARIONETTE_FLAVOR is rune or ship, not '$MARIONETTE_FLAVOR'" >&2; exit 1 ;;
esac

# package_file VERSION SYSTEM: the file name of a package (macos-arm64, macos-x64, linux-x64, windows-x64).
package_file() {
  case "${MARIONETTE_FLAVOR:-rune}-$2" in
    # The website and the Electron updater know these names. An Intel Mac takes the
    # zip with no "arm64" in its name.
    ship-macos-*) echo "Marionette-$1-${2#macos-}-mac.zip" ;;
    ship-linux-*) echo "Marionette-$1.AppImage" ;;
    ship-windows-*) echo "Marionette-$1-Setup.exe" ;;
    rune-macos-*) echo "Marionette-Rune-$1-$2.zip" ;;
    rune-linux-*) echo "Marionette-Rune-$1-$2.AppImage" ;;
    rune-windows-*) echo "Marionette-Rune-$1-$2-Setup.exe" ;;
    *) echo "no package for the system '$2'" >&2; return 1 ;;
  esac
}
