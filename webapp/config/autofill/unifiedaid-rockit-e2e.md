# UnifiedAID: Rockit emulator test of pump-tandem, what a run can reach, and what the form's choices mean

Facts about the test machines and the app, for filling in this test's form. The pull request and its
code are the authority on what changed; these facts say where it can be seen. Every value a run shows
is made up: no real or simulated pump answers, and no sensor or watch is ever reached.

## What the change is

open-source-aid/pump-tandem is a Rust library for Tandem pumps, following the open-source-aid
unified driver guideline. The Rockit apps build it in as a submodule of their superproject
(Nascence-Biomed/rockit), and Rockit's Tandem driver (rockit-driver-tandem) uses it. The phone app
and the watch reach it only through that driver.

## What a run does

1. Checks out the Rockit superproject (the form's "Rockit branch", blank: main) with its submodules
   at their pins, and pump-tandem at the pull request's head instead of its pin.
2. Runs pump-tandem's own tests (cargo test over its workspace, with all features, as its own CI
   runs them), inside the superproject's checkout so Rockit's patches apply. The dependencies are
   fetched first; the tests then run offline. A failing test fails the run, whatever the agent
   finds, and its log is kept in the run. A check in the run says which commit was tested.
3. Builds the phone app with the change for the phone the form chose (an Android emulator, or an
   iPhone Simulator) and, with the watch, the Pebble watch app's emulator demo variant in the Pebble
   emulator. Launches the app, plain and in a staged start, and takes screenshots.
4. Hands over to a testing agent for the agent time limit. It sees only "What to test" and the pull
   request (title, description, branches, commits), and is told which pump the change affects and
   what the library's tests found. It reads screenshots, taps, swipes, types, presses the watch's
   buttons and reads the logs. It records notes and screenshots and ends with a verdict.

## What the emulators can show of a pump library change

- Choosing the pump in the phone app's setup, and the setup's steps up to where the pump has to
  answer (Find your pump and its pairing). With no pump answering, the setup stops there.
- How the app behaves when no pump answers: messages, retries, timeouts.
- Texts and screens that name the pump.
- A staged start opens Home past the setup with made-up values and a staged pump (a YpsoPump at a
  placeholder address, not a Tandem pump), which refuses every command.
- On the watch, the demo variant's made-up status.

## Out of reach

A pump that answers (there is no simulated Tandem pump in these runs), real Bluetooth, pairing,
any command to a pump, the link between the phone and the watch, and anything only real hardware or
a release build shows. The library's own tests are where its protocol logic is exercised.

## The form's choices

- Phone: Android emulator (GitHub-hosted, usually the quicker) or iPhone Simulator (self-hosted macOS
  workers). A change to the library is shared by both apps, so either shows it.
- Watch: the Pebble emulator, or no watch. Without the watch a run is shorter and the agent's time
  goes to the phone.
- Rockit branch: the superproject branch the change is built into.
- Agent time limit and model: how long the agent drives the app, and which Claude model it is.
