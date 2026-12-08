"""Validate the environment and report which features are configured.

Usage (from the backend directory):

    python -m scripts.check_env

Prints variable *names* only, never values. Exits with status 1 when the
configuration is invalid.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError


def main() -> int:
    from app.config import Settings

    try:
        settings = Settings()
    except ValidationError as exc:
        print("Configuration is INVALID:")
        for error in exc.errors():
            location = ".".join(str(part) for part in error["loc"]) or "settings"
            print(f"  - {location.upper()}: {error['msg']}")
        return 1

    print(f"Configuration is valid (APP_ENV={settings.app_env}, DEMO_MODE={settings.demo_mode}).")
    print(f"Gemini Live model: {settings.gemini_live_model}  voice: {settings.gemini_voice}")
    print(f"Public HTTPS origin: {settings.public_origin or '(not set)'}")
    print(f"Twilio Media Stream URL: {(settings.public_ws_origin or 'wss://<not set>') + '/ws/media'}")
    for feature, info in settings.feature_report().items():
        state = "ready" if info["configured"] else "missing " + ", ".join(info["missing"])  # type: ignore[arg-type]
        enabled = "" if info["enabled"] else " (disabled)"
        print(f"  {feature:<10} {state}{enabled}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
