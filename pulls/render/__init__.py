"""Drawing what GitHub sends: sanitised markdown, proxied media, diffs and the file tree.

Nothing here talks to GitHub except the media proxy (through the gateway). Everything that comes
from a pull request is untrusted: it is cleaned or escaped here before a template shows it.
"""
