# Rockit PebbleOS test: what a run can reach, and what the form's choices mean

Facts about the test machines, the watch and the app, for filling in this test's form. The pull
request and its code are the authority on what changed; these facts say where it can be seen. Every
value a run shows is made up: no real pump, sensor or watch is ever reached.

## What the change is

Nascence-Biomed/rockit-pebbleos is the watch's operating system, a fork of PebbleOS. Rockit's watch
app runs on it. A change here is to the firmware, not to the watch app or the phone app.

## What a run does

1. PebbleOS's own tests, on the pull request's head as it is (not rebased onto its base branch), in
   PebbleOS's CI image on Linux:
   - the unit tests;
   - release firmware for the asterix, obelix (dvt, pvt) and getafix (dvt, dvt2) boards, built and
     bundled;
   - the qemu_emery firmware with a virtual Bluetooth controller, and its integration tests.
   These show in the run, and a failure fails it, but the verdict comes from the emulator test below.
2. The emulator test, on Android only: the Rockit superproject (the form's "Rockit branch", blank:
   main) with its submodules at their pins, the phone app built for an Android emulator, and the
   qemu_emery watch firmware built from the pull request's head. Rockit's watch app is built against
   the SDK the superproject pins (watch/sdk.lock), not one from the change, so the run also shows
   whether apps built against that SDK still run on the changed firmware. A check in the run says
   which firmware commit the watch ran.
3. The watch app's emulator demo variant, and its fake-pump demo variant, are installed and run on
   that firmware in the Pebble emulator. The phone app is launched, plain and in a staged start.
4. A testing agent then has the agent time limit. It sees only "What to test" and the pull request
   (title, description, branches, commits), and is told the change is to the watch's operating
   system. It reads screenshots of the phone and the watch, presses the watch's four buttons (back,
   up, select, down), taps and types on the phone, and reads the phone's log and the watch's log.
   It records notes and screenshots and ends with a verdict.

## The watch

- The Pebble emulator is the emery platform (qemu_emery). Other boards' firmware is only built, never
  run.
- The phone and the watch cannot link in the emulators, so the watch app shows "No CGM from phone
  yet" and its status ring; its menus and screens can be reached with its buttons. The demo variant
  shows made-up values.

## Out of reach

Real Bluetooth (a watch pairing, a pump, a sensor), the link between the phone and the watch, other
boards' hardware and their displays, the compliance checks (commit messages, formatting), the second
firmware slot, the iPhone, and anything only real hardware shows (battery, vibration, sensors on the
watch, power use).

## The form's choices

- Rockit branch: the superproject branch whose apps run beside the changed firmware.
- Agent time limit and model: how long the agent drives the phone and the watch, and which Claude
  model it is.
