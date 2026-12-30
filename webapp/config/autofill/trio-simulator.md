# Trio simulator test: what a run can reach, and what the form's choices mean

Facts about the test machines and the app, for filling in this test's form. The pull request and its
code are the authority on what changed; these facts say where it can be seen.

## What a run does

1. Builds Trio with the pull request. For a pull request on one of Trio's submodules (TandemKit,
   OmnipodKit, LoopKit and the others), it builds a Trio branch that has that submodule, with the
   submodule at the pull request's head. The form's "Trio branch" names that Trio branch; blank lets
   the run pick.
2. Installs it on an iPhone simulator running iOS 26, and with the watch, on a paired Apple Watch
   simulator too.
3. Marks onboarding complete, launches Trio, adds the CGM and the pump the form chose, connects Trio
   to the local Nightscout if the form asked for one, and leaves Trio on its home screen.
4. Hands over to a testing agent for the agent time limit. That agent sees only "What to test" and
   the pull request (title, description, branches, commits). It reads screenshots, taps by visible
   label, types, swipes, waits, and reads the app's logs (Trio's own log, TandemKit's log, the
   device log). It records notes and screenshots and ends with a verdict.
5. A separate pass reads the run and picks the screenshots for the report.

## Where things are in Trio

- Home has a tab bar: Main, History, Add Treatment (+), Adjustments, Settings. On iOS 26 the tabs
  are icons (chart, clock, plus, sliders, gear).
- Main: glucose, the chart and forecast, IOB and COB, and the pump and CGM in the header. Tapping
  the CGM bubble opens the CGM's settings. Pulling the screen down forces a loop cycle where the
  dosing mode enacts doses.
- History: treatments, glucose readings and pump events.
- Adjustments: overrides and temporary targets.
- Settings lists Devices, Therapy, Algorithm, Features, Notifications, Services and Live Activity,
  with the branch and version at the bottom.
  - Settings ▸ Devices ▸ Insulin Pump: the pump. Tapping it opens the pump driver's own settings
    screen (for the Tandem pump, TandemKit's, titled "Tandem Mobi"; for an Omnipod, the pod's).
  - Settings ▸ Devices ▸ CGM (newer Trio calls the row "Continuous Glucose Monitor"): the Glucose
    Simulator and its tuning (center value, amplitude, noise, scenario), or the emulated sensor's own
    screens (LibreLoop's or G7SensorKit's), with "Pair new sensor".
  - Settings ▸ Devices ▸ Smart Watch: the watch's options.
  - Settings ▸ Therapy: units and limits (max bolus, max basal), basal rates, carb ratios, insulin
    sensitivities, glucose targets.
  - Settings ▸ Algorithm: the oref settings (autosens, SMB, dynamic settings and the rest).
  - Settings ▸ Services ▸ Nightscout: Connect (URL, API secret), Upload ("Allow Uploading to
    Nightscout", "Upload Glucose") and Fetch.
  - Settings ▸ Live Activity ▸ Enable Live Activity: off by default.
- A bolus asks for Face ID.
- Device picker rows are the only controls with accessibility identifiers; everything else is
  found by its visible label.
- Onboarding, which the run skips: welcome, startup information, overview, Nightscout ("Skip
  Nightscout Setup"), units and pump, glucose target, basal, carb ratio, insulin sensitivity,
  delivery limits, algorithm, autosens, SMB, target behaviour, notifications, Bluetooth, "Get
  Started". The agent can walk it again with the harness's onboarding flow, which costs several
  minutes of its time.

## What the simulator can show

- Everything a phone shows: the Lock Screen, Live Activities (once enabled, from the next glucose
  reading), the Dynamic Island (with Trio in the background), notifications and iOS alerts.
- Face ID: a face is enrolled, and the agent can answer a prompt with a match or a refusal.
- The Apple Watch app, when Devices includes the watch: its screens, the Digital Crown, a bolus from
  the watch.
- What Trio sends to Nightscout and its Nightscout settings, when "Local Nightscout" is on. Without
  it there is no Nightscout to reach.
- Out of reach: real Bluetooth (a real pump, sensor or pairing), NFC, the camera, other apps such as
  Dexcom's, a Nightscout on the internet, Apple Health, and anything only a build setting or a unit
  test exercises.

## The fake devices

- CGM, by the form's "CGM" choice:
  - Glucose Simulator: Trio's own simulated CGM, a reading every few minutes along a wave (about 77
    to 120 mg/dL as set up). It has no driver code of a real sensor.
  - Emulated Libre 3 (libre3sim): a FreeStyle Libre 3 emulated behind a stand-in for Bluetooth, driven
    by LibreLoop, Trio's real driver for it. The run pairs it through the app's own screens (Home ▸
    Add CGM ▸ FreeStyle Libre 3 / 3+) before the agent starts. The sensor starts already worn for 3
    hours of its 14 days, so it has readings at once.
    - The agent can set its glucose (steady, a wave or a random walk, 40 to 400 mg/dL), drop the link
      once, put it out of range for some minutes, end it early (terminated, replaced, failed
      insertion), and put a new unpaired sensor in its place, of any age: one still in its applicator
      starts with an hour of warmup, one near its 14 days shows expiry. It can read the sensor's own
      log and LibreLoop's. So pairing, a sensor change, warmup, missed readings, reconnecting,
      backfill and the sensor's end can be exercised.
    - The sensor sends a reading every minute. LibreLoop passes about one in five on to Trio, so
      Trio's glucose still changes about every 5 minutes, and a value the agent sets can take 6
      minutes to show.
    - The emulator answers for the sensor's NFC tag, so nothing tests the NFC scan itself, real
      Bluetooth or a real sensor's accuracy.
  - Emulated Dexcom G7 (g7sim): a Dexcom G7 emulated behind the same kind of stand-in, driven by
    G7SensorKit, Trio's real driver for it, paired directly by the sensor's code with no Dexcom app.
    The run pairs it through the app's own screens (Home ▸ Add CGM ▸ Dexcom G7 / ONE+ / Stelo ▸ Pair
    Sensor) before the agent starts. The sensor starts already worn for 3 hours, and the app
    backfills those readings when it pairs.
    - The sensor makes a reading every 5 minutes; the app connects for a few seconds, collects it and
      is disconnected again. So "disconnected" or "Waiting for next reading" between readings is
      normal, and whatever the agent changes shows at the next reading, up to 6 minutes later.
    - The agent can set its glucose (steady, a wave or a random walk), take it out of range for some
      minutes (12 or more to miss readings, which the app then backfills), make its readings report a
      state instead of a glucose (warmup, noise, needs calibration, sensor issue, session expired),
      end it (failed, expired, ended), make it forget the app so that the app pairs again, and put a
      new unpaired sensor in its place, in its 27 minutes of warmup if asked. It can list the
      sensor's readings, each with how the app got it (live, by backfill or not at all), to compare
      with Trio's own, and read the sensor's log and G7SensorKit's.
    - "Scan Applicator" always answers with the first sensor's code, as the simulator has no camera.
      For a sensor change the agent types the new sensor's code ("Enter Code by Hand").
    - Seen working in the harness's own runs on Trio's dev with the Pump Simulator: pairing, live
      readings and backfill, pairing again after the sensor forgot the app, a failed sensor, a sensor
      change, a warmup reading, and uploads to the local Nightscout. Not tried there: the emulated
      Tandem pump or the watch beside it, losing the Bluetooth bond on one side, a 15-day sensor,
      ONE+ or Stelo, and a sensor reaching the end of its days. If the change needs one of those, a
      step can ask for it, but should say that a failure may be the test setup's.
    - Nothing tests the camera's scan, the Dexcom app beside Trio, real Bluetooth or a real sensor's
      accuracy.
- Pump, by the form's "Pump" choice:
  - Pump Simulator: Trio's mock pump (200 U, 100 % battery). Every command succeeds at once, and it
    has no driver code of a real pump. Right for Trio's own screens, treatments and algorithm.
  - Emulated Tandem pump (faketandem): a Tandem Mobi emulated over a local socket, driven by
    TandemKit's real driver. TandemKit's setup and pairing (code 123456), its settings screens
    (Settings ▸ Devices ▸ Insulin Pump ▸ Tandem Mobi), feature flags (View Debug Options ▸ Feature
    Flags), alerts, alarms and malfunctions, cartridge change and fill tubing and cannula,
    boluses, temp basals, suspend and resume, the pump's history log and its clock can all be
    exercised. The agent can act as the pump: hold its button (fill tubing), raise and clear
    alerts and alarms, set reservoir and battery, change its clock, start a bolus or temp basal
    from the pump, and make it refuse, delay, drop or disconnect a message. A pull request on
    TandemKit always runs on this pump. The app computes IOB with its own model, so it will not
    equal the pump's figure.
  - Emulated Omnipod DASH or Emulated Omnipod 5: a pod emulated behind a stand-in for Bluetooth,
    driven by OmnipodKit's real driver. Pairing, priming (about a minute), cannula insertion, the
    pod's settings screens, deactivation and pod changes, faults (occlusion, empty reservoir,
    expiry), alerts, low reservoir, pod age, and commands the pod never answers can be exercised. A
    bolus runs at a real pod's pace, about 40 seconds per unit. It needs a Trio whose OmnipodKit
    looks for the emulator (dev has it).
- Local Nightscout, when the form turns it on: a real Nightscout (15.0.9) beside the simulator, empty
  at the start, with Trio connected to it and uploading, glucose included. The agent can list the
  entries, treatments, device statuses and profiles it holds, see every request Trio made with its
  status and body, make requests fail (an error status, a refused connection, a slow answer) for a
  time or until it clears the failure, and take a screenshot of Nightscout's own page. Trio uploads
  when something new is stored (a reading, a loop, a dose, carbs) and does not retry by itself: what
  failed goes up with the next upload of its kind, up to 5 minutes later for glucose.
- TandemKit hides features that are still being validated behind feature flags (Control-IQ Support
  is off by default). A flag that is off hides its feature entirely; the agent can turn one on when
  the steps say which.

## The form's choices

- Pump: all four are offered for every repository, except that a pull request on TandemKit always
  runs on the emulated Tandem pump. Pick the pump whose code the change runs through:
  - A change in a pump's driver (TandemKit, OmnipodKit), or in Trio's code for one pump (its row in
    the Add Pump picker, the alerts catalogued for it, a reading taken from its pump manager): that
    pump's emulator. The Pump Simulator has none of that pump's code, so it cannot show the change.
  - A change to Trio's own screens, treatments or algorithm that no driver touches: the Pump
    Simulator, the quickest to set up. An emulated pump suits a change in how Trio handles what a
    real driver reports (its alerts, reservoir, delivery errors).
  - The emulated Tandem pump needs a build with TandemKit. For a pull request on Trio itself,
    check that code/.gitmodules at its head lists TandemKit. For one on a submodule, a blank Trio
    branch picks a branch that has it.
  - A change to the Add Pump picker or to a driver's setup needs that pump with "Agent pairs it",
    since an already paired pump hides the picker.
- Pump setup (emulated pumps only):
  - Already paired: the run starts with the pump paired and running. The driver reports none of the
    pump's history from before it started.
  - Agent pairs it: the pump is left unpaired and the agent walks the app's own setup (Settings ▸
    Devices ▸ Insulin Pump ▸ Add Pump ▸ Tandem, or Omnipod). Needed to test setup, pairing, Load
    Pump History, and how a driver reads and dates the pump's history and clock at setup. It takes
    several minutes of the agent's time.
- Pump history (emulated Tandem pump only): what the pump did before the app connected.
  - None: a new pump, no history, no IOB.
  - Recent doses: 6 hours of pump and app boluses (one stopped short), a 0 % temp, a suspend and
    resume, and a 150 % temp still running; about 3.2 U IOB.
  - Let the harness choose: a small model picks one to four history presets from the pull request
    (pump resets, clock changes and trips, shelf mode, pump-only or app-only doses), each tested in
    a round of its own from a new pump and a reinstalled app. The run takes several times longer.
- CGM (offered with the Pump Simulator and the emulated Tandem pump; with an emulated Omnipod the CGM
  is always the Glucose Simulator):
  - Glucose Simulator: the default, and right for any change that no CGM driver touches.
  - Emulated Libre 3: for a change in LibreLoop or in Trio's code for the Libre 3 (its row in the Add
    CGM picker, its settings, its alerts).
  - Emulated Dexcom G7: for a change in G7SensorKit or in Trio's code for the G7 (the same places).
  - Either, for a change in how Trio handles what a real CGM driver reports: gaps, late or backfilled
    readings, a lost sensor, warmup, a sensor's end. With no reason to prefer one, take the G7: every
    reading reaches Trio, the agent can check each one, and only it can report a reading without a
    glucose. Take the Libre 3 for what a G7 does not do: a reading every minute (LibreLoop passes only
    about one in five on to Trio, so the others reach Nightscout only if the change itself uploads
    them), or a link that stays up between readings and drops.
  - Pairing either adds a little to the setup. Neither does anything for other CGMs' drivers (Dexcom
    G6, Libre 2, Eversense) or for glucose from Dexcom Share, Nightscout or another app.
  - Each needs a driver that supports its emulator, or the run stops before it builds. Trio's dev and
    feat/tandem have both. A pull request on the driver has it when, at its head,
    code/LibreLoop/Pairing/LibreLoopSimulator.swift exists (LibreLoop), or
    code/G7SensorKit/Pairing/G7PairingService.swift exists and mentions CBSPeripheral (G7SensorKit).
    A pull request on Trio from an old branch may not.
- Local Nightscout (any pump): true for a change to what Trio uploads to Nightscout (glucose,
  treatments, device status, profile), to when it uploads or how it copes with a failed upload, or to
  its Nightscout settings screens. False, the default, for anything else: it adds to the setup and
  proves nothing there.
- Devices:
  - iPhone: the phone alone.
  - iPhone and Apple Watch: the Watch app too, on a paired watch simulator. For a change that can
    alter what the watch shows or does.
  - Let the harness decide: a small model reads the pull request and decides.
- Agent time limit: the testing agent's minutes (per round). Walking a pump setup, priming a pod,
  pairing a new sensor, waiting for glucose readings, uploads or a Live Activity, and long flows all
  need more.
- Model: the testing agent's model. Sonnet 5.6 by default; Opus 5.6 for long or subtle flows. Fable
  5.2 and Haiku 5.5 are there for a person to pick.
- Thinking level: how much the testing agent thinks as it works. Default leaves it to Claude Code
  and suits most tests; a higher level is slower and uses more of the agent's time limit.
- Trio branch (pull requests on a submodule only): the Trio branch to build with the submodule.
  Blank lets the run pick: dev, or the branch that has this submodule (feat/tandem for the Tandem
  pump).
