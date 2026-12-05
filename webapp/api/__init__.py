"""The JSON API, under /api/v1/: what the pages show, as data, for scripts and tools.

Read only. It answers to the same sign-in as the pages (the session cookie GitHub sign-in sets)
and passes the same gate (accounts.middleware), which answers in JSON under /api/. Like the pages
where the background sync runs, it reads only the database: no request here asks GitHub about a
pull request or asks a driver about a run. Starting, cancelling and autofilling stay on the pages,
behind their confirm steps.
"""
