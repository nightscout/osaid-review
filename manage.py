#!/usr/bin/env python
import os
import sys
from pathlib import Path


def main() -> None:
    # No database configured (no DATABASE_URL, no .env): local mode with automatic sign-in
    local = not os.environ.get("DATABASE_URL") and not Path(__file__).with_name(".env").exists()
    default = "osaid_review.settings_local" if local else "osaid_review.settings"
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", default)
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
