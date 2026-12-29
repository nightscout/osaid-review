# Loop simulator test: what a run can reach, and what the form's choices mean

Facts about the test machines and the app, for filling in this test's form. The pull request and its
code are the authority on what changed; these facts say where it can be seen.

## What a run does

1. Builds Loop from LoopWorkspace with the pull request. For a pull request on one of
   LoopWorkspace's submodules (Loop itself, TandemKit, OmnipodKit, LoopKit and the others), it
   builds a LoopWorkspace branch that has that submodule, with the submodule at the pull request's
   head. The form's "LoopWorkspace branch" names that branch; blank lets the run pick.
2. Installs it on an iPhone simulator running iOS 26, and with the watch, on a paired Apple Watch
   simulator too.
3. Marks onboarding complete with LoopOnboarding's mock therapy settings, answers the permission
   prompts, adds the CGM Simulator and the pump the form chose, and leaves Loop on its status
   screen.
4. Hands over to a testing agent for the agent time limit. That agent sees only "What to test" and
   the pull request (title, description, branches, commits). It reads screenshots, taps by visible
   label, types, swipes, waits, and reads logs: Loop writes no log of its own, but TandemKit's log
   is there, and every pump and CGM manager's entries are in Loop's device log. It records notes
   and screenshots and ends with a verdict.
5. A separate pass reads the run and picks the screenshots for the report.

## Where things are in Loop

- Home is the status screen: the HUD at the top (glucose, loop status, pump), the charts (Glucose,
  Active Insulin, Insulin Delivery, Active Carbohydrates), and a toolbar of icons: Add Meal,
  Pre-Meal Targets, Bolus, Workout Targets, Settings. The icons' labels are only in the
  accessibility tree.
- Settings (the last icon) holds Closed Loop, the devices, Therapy Settings and the rest; "Done"
  closes it. The pump's row in Settings opens the pump driver's own settings screen (for the Tandem
  pump, TandemKit's, titled "Tandem Mobi"; for an Omnipod, the pod's).
- Tapping the pump or the CGM in the HUD opens that device's own settings.
- Loop runs open loop (Closed Loop off) on the mock therapy settings: correction range 105 to 110
  mg/dL, maximum basal 6 U/h, maximum bolus 8 U, glucose safety limit 75 mg/dL, insulin
  sensitivity 50 mg/dL/U, carb ratio 15 g/U, basal 1.2 U/h. Closed Loop can be turned on in
  Settings when the change is about automatic dosing.
- A bolus asks for Face ID.
- Onboarding is skipped. Its own screens are not reached unless the steps ask for them, at a large
  cost in the agent's time.

## What the simulator can show

- Everything a phone shows: the Lock Screen, notifications, iOS alerts and permission prompts.
- Face ID: a face is enrolled, and the agent can answer a prompt with a match or a refusal.
- The Apple Watch app, when Devices includes the watch: the loop ring, glucose, Carbs, Bolus,
  Pre-Meal and Preset or Workout on its first page, a chart page beside it, the Digital Crown, a
  bolus from the watch.
- Out of reach: real Bluetooth (a real pump, sensor or pairing), Nightscout, Apple Health, and
  anything only a build setting or a unit test exercises.

## The fake devices

- CGM: Loop's CGM Simulator, reading a sine curve around 110 mg/dL, one reading every 5 minutes.
  Its model is under its own settings ▸ Simulator Settings.
- Pump, by the form's "Pump" choice:
  - Pump Simulator: Loop's mock pump. Every command succeeds at once, and it has no driver code of a
    real pump. Right for Loop's own screens, treatments and algorithm.
  - Emulated Tandem pump (faketandem): a Tandem Mobi emulated over a local socket, driven by
    TandemKit's real driver. TandemKit's setup and pairing (code 123456), its settings screens,
    feature flags (View Debug Options ▸ Feature Flags), alerts, alarms and malfunctions, cartridge
    change and fill tubing and cannula, boluses, temp basals, suspend and resume, the pump's
    history log and its clock can all be exercised. The agent can act as the pump: hold its button
    (fill tubing), raise and clear alerts and alarms, set reservoir and battery, change its clock,
    start a bolus or temp basal from the pump, and make it refuse, delay, drop or disconnect a
    message. A pull request on TandemKit always runs on this pump. The app computes IOB with its own
    model, so it will not equal the pump's figure.
  - Emulated Omnipod DASH or Emulated Omnipod 5: a pod emulated behind a stand-in for Bluetooth,
    driven by OmnipodKit's real driver. Pairing, priming (about a minute), cannula insertion, the
    pod's settings screens, deactivation and pod changes, faults (occlusion, empty reservoir,
    expiry), alerts, low reservoir, pod age, and commands the pod never answers can be exercised. A
    bolus runs at a real pod's pace, about 40 seconds per unit. It needs a LoopWorkspace whose
    OmnipodKit looks for the emulator (next-dev has it).
- TandemKit hides features that are still being validated behind feature flags (Control-IQ Support
  is off by default). A flag that is off hides its feature entirely; the agent can turn one on when
  the steps say which.

## The form's choices

- Pump: all four are offered for every repository, except that a pull request on TandemKit always
  runs on the emulated Tandem pump. Pick the pump whose code the change runs through:
  - A change in a pump's driver (TandemKit, OmnipodKit), or in Loop's code for one pump (its row in
    the Add Pump list, a reading taken from its pump manager): that pump's emulator. The Pump
    Simulator has none of that pump's code, so it cannot show the change.
  - A change to Loop's own screens, treatments or algorithm that no driver touches: the Pump
    Simulator, the quickest to set up. An emulated pump suits a change in how Loop handles what a
    real driver reports (its alerts, reservoir, delivery errors).
  - The emulated Tandem pump needs a build with TandemKit. For a pull request on LoopWorkspace
    itself, check that code/.gitmodules at its head lists TandemKit. For one on a submodule, a
    blank LoopWorkspace branch picks a branch that has it.
  - A change to the Add Pump list or to a driver's setup needs that pump with "Agent pairs it",
    since an already paired pump replaces the Add Pump row.
- Pump setup (emulated pumps only):
  - Already paired: the run starts with the pump paired and running. The driver reports none of the
    pump's history from before it started.
  - Agent pairs it: the pump is left unpaired and the agent walks the app's own setup (Settings ▸
    Add Pump ▸ Tandem, or "Add Pump" ▸ Omnipod). Needed to test setup, pairing, Load Pump History,
    and how a driver reads and dates the pump's history and clock at setup. It takes several
    minutes of the agent's time.
- Pump history (emulated Tandem pump only): what the pump did before the app connected.
  - None: a new pump, no history, no IOB.
  - Recent doses: 6 hours of pump and app boluses (one stopped short), a 0 % temp, a suspend and
    resume, and a 150 % temp still running; about 3.2 U IOB.
  - Let the harness choose: a small model picks one to four history presets from the pull request
    (pump resets, clock changes and trips, shelf mode, pump-only or app-only doses), each tested in
    a round of its own from a new pump and a reinstalled app. The run takes several times longer.
- Devices:
  - iPhone: the phone alone.
  - iPhone and Apple Watch: the Watch app too, on a paired watch simulator. For a change that can
    alter what the watch shows or does.
  - Let the harness decide: a small model reads the pull request and decides.
- Agent time limit: the testing agent's minutes (per round). Walking a pump setup, priming a pod,
  waiting for glucose readings and long flows all need more.
- Model: the testing agent's model. Sonnet 5.6 by default; Opus 5.6 for long or subtle flows. Fable
  5.2 and Haiku 5.5 are there for a person to pick.
- Thinking level: how much the testing agent thinks as it works. Default leaves it to Claude Code
  and suits most tests; a higher level is slower and uses more of the agent's time limit.
- LoopWorkspace branch (pull requests on a submodule only): the LoopWorkspace branch to build with
  the submodule. Blank lets the run pick the pump's branch: the one that has this submodule,
  feat/tandem-next-dev for the Tandem pump, next-dev for an Omnipod.
