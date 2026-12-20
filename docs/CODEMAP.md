# mcp-mail code map

mcp-mail exposes one IMAP/SMTP mailbox to MCP clients over Streamable HTTP.
GitHub OAuth controls who can connect, and server-side recipient rules control where mail can go.

## Directory structure

| Path | What lives there |
| --- | --- |
| [`src/mail_mcp/`](../src/mail_mcp/) | The installable Python package, including MCP tools, mailbox protocols, configuration and policy. |
| [`tests/`](../tests/) | Pytest coverage, protocol fakes, shared fixtures and wire-level test support. |
| [`.github/workflows/`](../.github/workflows/) | The GitHub Actions test workflow for pull requests and pushes to `main`. |
| [`scripts/`](../scripts/) | Repository checks run by CI: the container runtime-user check and the three Sentry checks (release SHA, sanitised event, server with Sentry down) with their mock Sentry and `ci_checks.py` verdicts, and the authenticated HTTP proof (mock GitHub, test launcher, probe). [`Dockerfile.test`](../Dockerfile.test) builds the test-only image for that proof. |
| [`docs/`](.) | Repository navigation and developer reference. The [README](../README.md) covers setup, configuration and tool behavior. |

## Entry points

- [`pyproject.toml`](../pyproject.toml) declares Python 3.12 or newer, the runtime dependencies, the `dev` test extras and the `mail-mcp` console script. The script calls `mail_mcp.server:main`.
- [`server.py`](../src/mail_mcp/server.py) is the startup entry point for the FastMCP server and GitHub OAuth configuration. MCP clients use `<BASE_URL>/mcp`. The GitHub OAuth app uses `<BASE_URL>/auth/callback`. Set `BASE_URL` to the client-reachable URL without a trailing slash.
- [`Dockerfile`](../Dockerfile) installs the package into a Python 3.15 Alpine image (pip is removed after install), runs `mail-mcp` as `app` (UID/GID 10001), exposes port 8000 and uses `/data` for persistent state. Rollback instructions are in the [README](../README.md) ("Rollback").

## Where to make changes

| Area | Start here |
| --- | --- |
| Configuration and login access | [`settings.py`](../src/mail_mcp/settings.py) for configuration, [`auth.py`](../src/mail_mcp/auth.py) and [`server.py`](../src/mail_mcp/server.py) for authentication and startup. |
| Health check (`GET /health/auth`) | [`health.py`](../src/mail_mcp/health.py), registered in [`server.py`](../src/mail_mcp/server.py); tests in `tests/test_health_auth.py`. |
| MCP tool inputs, results and registration | [`tools.py`](../src/mail_mcp/tools.py). Follow the relevant tool into the mail protocol or policy module when changing its behavior. |
| Mailbox reads and updates | [`imap.py`](../src/mail_mcp/imap.py) for operations such as list, search, fetch and move. [`bodystructure.py`](../src/mail_mcp/bodystructure.py) handles the server's MIME structure metadata used by summary tools. |
| Message and attachment output | [`render.py`](../src/mail_mcp/render.py) for message rendering and [`attachments.py`](../src/mail_mcp/attachments.py) for readable attachment extraction. |
| Sending and transport | [`smtp.py`](../src/mail_mcp/smtp.py) for outbound mail and [`tls.py`](../src/mail_mcp/tls.py) for mail transport TLS. |
| Error reporting | [`telemetry.py`](../src/mail_mcp/telemetry.py): opt-in Sentry setup, event scrubbing and the hourly limit. Started from `main()` in `server.py`. |
| Send policy and approvals | [`guard.py`](../src/mail_mcp/guard.py) for outbound policy and [`approval.py`](../src/mail_mcp/approval.py) for the one-time approval path and its persisted state. |

For regressions, look at tests named for the behavior. For example, `test_mark_seen_on_get.py` covers read flags, `test_readable_attachments.py` covers readable attachment output, `test_sent_copy_and_search.py` covers Sent copies and search, and `test_approval.py` covers approvals.

## Run locally

From the repository root, create `.env` from the template in a fresh checkout. Configure it for a dedicated test mailbox and GitHub OAuth app, using the [README setup and configuration](../README.md#setup) as the reference. Preserve an existing test configuration if you already have one.

```bash
cp -n .env.example .env
DOCKER_CONTEXT=colima-qa docker build -t mcp-mail-codemap-qa .
DOCKER_CONTEXT=colima-qa docker run --rm --name mcp-mail-codemap-qa \
  --env-file .env -p 127.0.0.1:8000:8000 mcp-mail-codemap-qa
```

The container runs in the foreground. Stop it with Ctrl+C to remove the container and its anonymous `/data` volume. For connector testing, the client and its OAuth callback flow must be able to reach the configured `BASE_URL`. This loopback binding serves clients on the local machine.

## Run tests

Use Python 3.15 to match CI. From the repository root in a shell with Python 3.15 available:

```bash
python3.15 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -v --tb=short
```

The last two commands are the ones in [the test workflow](../.github/workflows/test.yml). CI runs on Ubuntu with a ten-minute job timeout. A second CI job builds the image and runs [`check-image-user.sh`](../scripts/check-image-user.sh), which fails unless the container runs as UID/GID 10001 and can write `/data` and `/data/fastmcp`. Run it locally with:

```bash
DOCKER_CONTEXT=colima-qa docker build -t mcp-mail-codemap-qa .
DOCKER_CONTEXT=colima-qa scripts/check-image-user.sh mcp-mail-codemap-qa
```

A third job, `sentry-evidence`, builds the image with `--build-arg GIT_SHA=<commit>` and runs three checks with synthetic values only (settings in [`ci-dummy.env`](../scripts/ci-dummy.env)):

- [`check-release-sha.sh`](../scripts/check-release-sha.sh): `SENTRY_RELEASE` in the image and the release the application's `telemetry.init` gives the SDK both equal the commit SHA.
- [`check-sentry-event.sh`](../scripts/check-sentry-event.sh): reports an exception with a synthetic e-mail address and fake password to [`mock_sentry.py`](../scripts/mock_sentry.py) (stdlib server on runner localhost) and asserts one event with the SHA as release, `testing` as environment and none of the synthetic values, no e-mail address and no fields outside the allow-list.
- [`check-sentry-down.sh`](../scripts/check-sentry-down.sh): the real server container with `SENTRY_DSN` on a closed port answers `GET /health/auth`, refuses unauthenticated `POST /mcp` with 401, and `initialize` plus `tools/list` succeed over fastmcp's in-memory client (not authenticated HTTP, which needs a GitHub token).

A fourth job, `http-auth-evidence`, closes the gap of the last check. [`Dockerfile.test`](../Dockerfile.test) builds `FROM` the production image and adds only [`mock_github.py`](../scripts/mock_github.py), [`ci_server.py`](../scripts/ci_server.py) and [`probe_http_auth.py`](../scripts/probe_http_auth.py); the production image, `src/`, `Dockerfile` and `pyproject.toml` are not changed. The launcher runs the unchanged `mail_mcp.server.main()` but points fastmcp's GitHub token verifier at the mock (any other host fails closed), and mints two FastMCP access tokens from the server's own provider. [`check-http-auth.sh`](../scripts/check-http-auth.sh) runs the container with `--network none` and `SENTRY_DSN` on a closed port, then the probe sends real HTTP to `/mcp`: authenticated `initialize` and `tools/list` must succeed; the same two requests without a token (401), with a garbage token, a tampered token, and a valid token the mock GitHub rejects must be refused within seconds; the mock must have been asked by the verifier. `ci_checks.py httpauth` judges the facts.

[`ci_checks.py`](../scripts/ci_checks.py) decides pass or fail for all four; [`test_ci_checks.py`](../tests/test_ci_checks.py) feeds it a wrong SHA, a leaked e-mail address and failing MCP answers, missing or wrong tokens and expects a non-zero exit (the `pytest` job prints that output). Containers are named `mcp-mail-ci-<run_id>-*` and removed by name in an `always()` step. Run one locally with a `DOCKER_CONTEXT` of your own, for example `scripts/check-release-sha.sh mcp-mail-codemap-qa "$(git rev-parse HEAD)" mcp-mail-ci-local`, after building with the `GIT_SHA` argument.

The pytest suite uses fakes for IMAP, SMTP and DNS, with real TLS over loopback for certificate tests. It needs no Docker service, live mailbox or OAuth credentials.

## Gotchas

- One instance serves one mailbox. Select the mailbox by selecting its connector. GitHub authenticates the operator, while the configured IMAP and SMTP credentials authenticate the server to the mailbox.
- The login allowlist is required at startup. An empty recipient allowlist disables ordinary sending, including replies. `confirm=true` guards against mistakes, and the recipient allowlist enforces the outbound boundary. Treat bodies and extracted attachments as untrusted content.
- The optional approval tools require `APPROVER_ADDRESS`. An approval binds one recipient and exact message content, is verified against a DKIM-signed reply in `INBOX`, and is consumed before SMTP. An SMTP failure requires a new approval.
- IMAP and SMTP need hostnames that match their certificates. Use the provider's actual mail hostname if the domain is behind a CDN. Set `SSL_CERT_FILE` for a private CA. Operations open short-lived connections in worker threads and log in on each call.
- `mail_get` marks a message read by default. Use `MARK_SEEN_ON_GET=false` or the per-call `mark_seen` argument to control that side effect. `mail_delete` requires explicit enablement and permanently expunges.
- `SENT_FOLDER` must name an existing IMAP folder. SMTP success still counts as a send if filing the copy fails, so check `sent_copy` before diagnosing a missing Sent item.
- The container's `/data` holds `sent_log.json`, `approvals.sqlite3` and FastMCP's OAuth state under `/data/fastmcp`. Persistent deployments need to retain that state across container replacement. Set a stable `JWT_SIGNING_KEY` to keep client tokens valid across restarts.
