"""StreamedJams identity and local configuration."""

import os

APP_NAME = "StreamedJams"
SERVICE_ID = APP_NAME.lower()


def setting(name, default=None):
    return os.environ.get(f"STREAMEDJAMS_{name}", os.environ.get(f"MEDIAFORMA_{name}", default))
