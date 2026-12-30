#!/bin/bash
# Drives the app in a real X11 window: start, the first-run dialog, a turn, the palette, a
# resize, Ctrl+W.
# Input goes to the X server through xdotool, as from a keyboard and a mouse.
# Each step writes a grab of the screen to OUT. The exit status is 0 only when the window
# opens, the app lives through each step, and Ctrl+W ends the process.
# Env: DISPLAY, MARIONETTE_URL, MARIONETTE_TOKEN, SESSION.
# Usage: linux_window.sh OUT EXE
set -u
out=$1
exe=$2
mkdir -p "$out"

grab() {
  import -window root "$out/$1.png"
  echo "grab $1"
}

alive() {
  if ! kill -0 "$app" 2> /dev/null; then
    echo "::error::the app ended before step $1"
    tail -40 "$out/app.log"
    exit 1
  fi
}

RUST_BACKTRACE=1 "$exe" --session "$SESSION" > "$out/app.log" 2>&1 &
app=$!

win=$(timeout 90 xdotool search --sync --onlyvisible --name Marionette | head -1)
if [ -z "$win" ]; then
  echo "::error::no Marionette window in 90 s"
  tail -40 "$out/app.log"
  exit 1
fi
xwininfo -id "$win" > "$out/window.txt"
echo "window $win"
xdotool windowactivate --sync "$win"
echo "focus $(xdotool getwindowfocus) (window $win)"

sleep 8
alive start
grab 01-start

# A backend with no provider opens "Connect a model" (as React). Escape closes it.
xdotool key Escape
sleep 2
alive onboarding
grab 01b-no-dialog

# "New session" in the rail. The focus stays on that button (as in React), so a space would
# press it again: Ctrl+L puts the focus in the composer first.
xdotool mousemove --window "$win" 75 55 click 1
sleep 2
xdotool key ctrl+l
sleep 0.5
xdotool type --delay 40 "Say hello from the Linux window."
sleep 1
alive type
grab 02-typed

xdotool key Return
sleep 15
alive turn
grab 03-turn

xdotool key ctrl+k
sleep 2
xdotool type --delay 60 "set"
sleep 2
alive palette
grab 04-palette
xdotool key Escape
sleep 1

xdotool windowsize "$win" 1000 680
sleep 3
alive resize
grab 05-resized
xwininfo -id "$win" > "$out/window-resized.txt"

xdotool key ctrl+w
for _ in $(seq 1 20); do
  kill -0 "$app" 2> /dev/null || break
  sleep 0.5
done
if kill -0 "$app" 2> /dev/null; then
  echo "::error::Ctrl+W did not end the app in 10 s"
  grab 06-after-close
  kill "$app"
  exit 1
fi
wait "$app"
status=$?
echo "app exit status $status"
[ "$status" -eq 0 ]
