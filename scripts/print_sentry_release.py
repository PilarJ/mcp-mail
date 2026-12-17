# Runs inside the image (docker run --entrypoint python IMAGE - < this file).
# Starts Sentry through the application's own telemetry.init and prints the
# release the SDK ended up with.
import sentry_sdk

from mail_mcp import telemetry
from mail_mcp.settings import load_settings

assert telemetry.init(load_settings()), "telemetry.init did not start Sentry"
print(sentry_sdk.get_client().options["release"])
