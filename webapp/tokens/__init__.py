"""Personal API tokens: a person makes, names, lists and revokes their own on the API tokens page
(tokens.views), and a script sends one as `Authorization: Bearer osr_...` to /api/.

A token is shown once, when it is made. Only its SHA-256 is kept (it is 32 random bytes, so a
slow hash would add nothing), with a short prefix to tell tokens apart on the page. Every token
expires (EXPIRY_DAYS), may be read only, and is revoked by its owner from a browser session: a
token cannot make or revoke tokens (the page is not under /api/, where tokens are read).

A request with a token passes the same gate as a session (accounts.middleware) and is the same
person to every check after it. The one difference is where the person's access decisions are
kept between checks: on the token row instead of in the session (accounts.access), for the same
ACCESS_RECHECK_SECONDS. What a token request cannot use is the person's own GitHub token, which
only a browser sign-in has; see accounts.access.user_token.
"""
