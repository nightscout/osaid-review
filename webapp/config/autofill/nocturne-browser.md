# Nocturne browser test: what a run can reach, and what the form's choices mean

Facts about the test machines and the app, for filling in this test's form. The pull request and its
code are the authority on what changed; these facts say where it can be seen. Every value a run shows
is made up: no real person's data, device or account is ever reached.

## What a run does

1. Builds the pull request's production API and web images, as Nocturne's own end-to-end tests build
   them (e2e/scripts/stack.ts), on a GitHub-hosted Linux machine with no secrets.
2. Starts Nocturne's end-to-end stack on a fresh machine: those two images, a throwaway Postgres and
   the fake vendors in e2e/mocks. The stack's own files (e2e/docker-compose.yml, the fake vendors, the
   database roles in docs/postgres) are the base commit's, not the pull request's.
3. Creates one tenant, `demo`, with the form's data, signs a browser in as its owner through the
   dev-only login link, and screenshots the dashboard. If that fails, the run stops there.
4. Hands over to a testing agent for the agent time limit. It sees only "What to test" and the pull
   request (title, description, commits, the list of changed files), never the code. It drives a
   Chromium browser: reads pages, clicks, types, fills forms, reads the console and network requests,
   runs JavaScript in the page, and takes screenshots. It can upload made-up glucose readings and
   treatments through the v1 API as an uploader would (a new reading reaches the dashboard in seconds),
   see what a fake vendor was asked, and read the API's and the web server's logs. It records each
   step with a screenshot and ends with a verdict.

## The app

- The sidebar (a menu button on a phone-sized window): Dashboard, Calendar; Therapy (Timeline,
  Profiles, Patient record); Reports (Executive summary, AGP, Glucose distribution, Data quality,
  Estimated A1c, Custom reports, Year overview, Day-by-day, Day in review, Week to week, Comparison,
  Hourly patterns, Step count, Heart rate, Sleep, Treatment log, Basal rate analysis, Insulin delivery,
  Site change impact, Insulin dosing profile, Battery, and the Loop analysis reports: Daily profile,
  Meals and events, Prediction accuracy, Loop health, Settings evidence, Recurring events); Wrapped,
  Goals, Clock, People, Food, Meals, Packing; Alerts (Rules, Simulator, Do not disturb, History,
  Sounds); Trackers, Notifications, Community; Move from Nightscout, Compatibility.
- Settings: Account, Appearance (light or dark, and the colour themes), Teams, Discord; Setup, Site
  details, Patient record, Therapy, Data quality, Connectors and apps, Sharing and privacy, Audit log.
  Platform administration refuses the tenant's owner, which is expected.
- Below 768 pixels wide the layout is the phone one.

## The data

- Made-up history (14 or 90 days, up to the moment the run starts; nothing new arrives by itself):
  CGM readings every five minutes, fingersticks, calibrations; boluses, carbs, temporary basals,
  glucose checks and notes; loop device status in Trio's shape (predictions, reservoir, batteries); a
  therapy profile and its activations; site and device changes; sleep, heart rate, steps, weight, a lab
  HbA1c; trackers, alert rules with past alarms and a few notifications; pump modes, overrides,
  exercise, illness and travel; a food library with meals; a patient record; a time zone history; a
  clock face; a do not disturb window.
- The tenant has no connectors set up, no other members, no share links and no API tokens.
- An empty tenant has none of it: the dashboard's first-reading empty state, and setup flows that
  start from nothing. The agent can still upload readings and treatments.

## Fake vendors

A connector set up in Connectors and apps can be pointed at the fake Nightscout (to read from, to
write back to, or to move from with Move from Nightscout), the fake Eversense, or the fake Google
Health (steps, heart rate, weight, sleep). These connectors can be tested end to end; their addresses
and test secrets are given to the agent.

## Out of reach

Every other connector's real service (Dexcom, LibreLinkUp, CareLink, Glooko, Gluroo, Tandem, Tidepool,
Twiist, MyLife, Oura, MyFitnessPal, Home Assistant, another Nocturne), passkeys (registering one,
signing in with one, recovery), email, push notifications, the chat bots (Discord, Telegram, Slack),
the native apps (desktop, widgets, Android, iOS), the marketing site, anything needing a second tenant
or a platform administrator, and the release build's WebAssembly UI step, which the end-to-end build
skips. An API-only change can be seen through the screens that read that API, or through what the
agent uploads.

## The form's choices

- Window: desktop (1440 by 900) or phone (390 by 844, with touch). A change to the phone layout, the
  sidebar's menu or touch handling is tested on the phone; the rest on desktop.
- Data: 14 days suits most changes; 90 days suits reports that need a longer history (Year overview,
  Week to week, Comparison, Estimated A1c, Wrapped); an empty tenant suits first-run states, empty
  states and setup.
- Colour scheme: dark (the app's default) or light. A change to colours, a theme or a chart's styling
  is worth a run in each.
- Language: the browser's language, English by default. A change to translations or to text in one
  language is tested in that language.
- Agent time limit and model: how long the agent drives the app, and which Claude model it is.
