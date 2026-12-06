"""The JSON API, under /api/v1/: what the pages show, and their buttons, for scripts and tools.

It answers to the same sign-in as the pages and passes the same gate (accounts.middleware), which
answers in JSON under /api/. The reads use only the database: none asks GitHub about a pull
request or a driver about a run. The writes (api.writes) are the pages' buttons, through the
pages' own code (autofill.ask, runs.flow, pulls.sync), so they check, limit and refuse exactly as
the pages do.
"""
