// The update from the Electron app (docs/switch.md). Its updater, Squirrel.Mac, puts this app in the
// place of the old one. Then it opens the app through its own helper, at the same path as before:
//
//   Marionette.app/Contents/Frameworks/Squirrel.framework/Resources/ShipIt ___launch___ <the app>
//
// That path is in the new app now. Without a program there, the app closes for the update and does
// not open again. This program opens the app, and does nothing else.
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
  if (argc < 3 || strcmp(argv[1], "___launch___") != 0) return 1;
  execl("/usr/bin/open", "open", argv[2], (char *)0);
  return 1;
}
