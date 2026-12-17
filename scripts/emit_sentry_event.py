# Runs inside the image (docker run --entrypoint python IMAGE - < this file).
# Starts Sentry through the application's own telemetry.init and reports one
# exception whose message and local variables hold synthetic personal data.
import sentry_sdk

from mail_mcp import telemetry
from mail_mcp.settings import load_settings

assert telemetry.init(load_settings()), "telemetry.init did not start Sentry"


def log_in() -> None:
    user_email = "user@example.invalid"
    fake_password = "ci-fake-password-Zq81"
    raise RuntimeError(f"login failed for {user_email} with {fake_password}")


try:
    log_in()
except RuntimeError:
    sentry_sdk.capture_exception()
sentry_sdk.flush(timeout=10)
