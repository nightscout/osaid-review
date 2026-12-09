# Rockit emulator test: what a run can reach, and what the form's choices mean

Facts about the test machines and the app, for filling in this test's form. The pull request and its
code are the authority on what changed; these facts say where it can be seen. Every value a run shows
is made up: no real pump, sensor or watch is ever reached.

## What a run does

1. Checks out the Rockit superproject (Nascence-Biomed/rockit) with its submodules at their pins. A
   pull request on the superproject is built as it is. A pull request on a submodule (rockit-phone,
   rockit-watch, a driver, aid-core and the others) is built into the superproject's branch the
   form's "Rockit branch" names (blank: main), with that submodule at the pull request's head.
2. Builds the phone app for the phone the form chose: a debug build for an Android emulator, or a
   Debug build for an iPhone Simulator. With the watch, it also builds the Pebble watch app in its
   emulator demo variant and runs it in the Pebble emulator.
3. Launches the app, takes a screenshot, then launches it again in a staged start (below) and takes a
   screenshot of Home, then the watch's first screen.
4. Hands over to a testing agent for the agent time limit. That agent sees only "What to test" and
   the pull request (title, description, branches, commits). It reads screenshots, taps by position
   or by visible text, swipes, types, presses the watch's four buttons (back, up, select, down),
   launches the app in any staged start, and reads the phone's log and the watch's log. It records
   notes and screenshots and ends with a verdict.

## The phone app

- A first launch is the setup: about 16 steps, among them the CGM, the pump (Find your pump and its
  pairing), permissions, the low reservoir alert, line and site, the watch, glucose units, insulin,
  basal rates, correction factor and carb ratio, AID targets, AID settings and bolus limits. The setup
  needs a paired pump before Home opens, and a run has none, so a plain launch stops at "Find your
  pump".
- A staged start opens the app past that with made-up values, in its own throwaway stores; nothing it
  does reaches a pump, watch or sensor, and the next plain launch is the app's real state again:
  - `done`: Home after a finished setup, with a Dexcom G6 and a YpsoPump at a placeholder address.
  - `fresh`: a first run.
  - a setup step's name (Basal, Targets, PumpSites, BolusLimits, Units and the rest): the setup
    opened at that step, the earlier answers made up.
  The iPhone's Debug build always has it. The Android build has it once rockit-phone carries the
  debug staged start; without it, an Android run tests the setup's screens up to "Find your pump".
- Home has a tab bar: Home, Pump, Add, Sensor. Staged on the iPhone, Home shows a made-up glucose
  reading in a ring with its trend, the chart with its forecast and a suggestion card, and a button at
  the top right opens the person's own sheet. Staged on Android, Home says no AID detail has been
  received yet, with a one-time hint card in front.
- Pump tab, staged: the YpsoPump's card. On the iPhone it shows a made-up reading (reservoir, battery,
  a temp basal); on Android it says the pump has not been read yet.

## The watch

- The Pebble emulator runs the watch app's demo variant. The phone and the watch cannot link in the
  emulators, so the watch shows "No CGM from phone yet" and its status ring, and its menus and screens
  can be reached with its buttons.
- The run also builds a fake-pump demo variant of the watch app; its build result is one of the run's
  checks.

## Out of reach

Real Bluetooth (a pump, a sensor, a watch pairing), the link between the phone and the watch, the key
server, Health and Health Connect data, any command to a pump (a staged pump refuses them all), and
anything only a release build, a unit test or real hardware exercises.

## The form's choices

- Phone: Android emulator (GitHub-hosted, usually the quicker) or iPhone Simulator (self-hosted macOS
  workers). A change to one platform's app is tested on that platform; a change both apps share (the
  Rust core, a driver) can be tested on either.
- Watch: the Pebble emulator, or no watch. Without the watch a run is shorter and the agent's time
  goes to the phone.
- Rockit branch: only for a submodule's pull request; the superproject branch it is built into.
- Agent time limit and model: how long the agent drives the app, and which Claude model it is.
