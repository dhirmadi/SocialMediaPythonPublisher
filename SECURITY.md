# Security Policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's
[private vulnerability report form](https://github.com/dhirmadi/SocialMediaPythonPublisher/security/advisories/new).

Describe the problem, the steps to reproduce it, and what an attacker could do with it. Do not include real
credentials or other people's data. Please keep the report private until a fix is released.

## Supported versions

Only the newest state of `main` receives security fixes. There are no maintained older versions, so check that the
problem still exists on the latest commit before you report it.

## Running it safely

- **Secrets** belong in the environment: a local `.env` file that only you can read (`chmod 600 .env`), or the
  settings of your host. In orchestrated mode they come from the orchestrator. Never commit them.
- **Admin login** is Auth0 only. Tokens for machine clients do not give admin rights. The full model is described in
  [Security & Privacy](docs_v2/04_Security_Privacy/SECURITY_PRIVACY.md).
- **`WEB_DEBUG=1` makes third-party traffic loggable.** Known credential shapes are redacted, but request URLs and
  response bodies with account identifiers are not. Do not leave it on in production.
- **`WEB_SECURE_COOKIES`** is on by default. Turn it off only for local work without HTTPS.

## Automated checks

CI enforces three blocking gates: dependency vulnerabilities, code security and secret scanning.
`make security` runs the first two locally.

- **Dependency vulnerabilities:** `security-scan.yml` runs `pip-audit` and fails on any advisory that is not listed
  in `.github/pip-audit-ignore.toml`.
- **Code security:** `bandit` runs as a pre-commit hook, which `code-quality.yml` also runs in CI.
- **Secret scanning:** gitleaks runs as a local pre-commit hook on `git commit`, scanning only the staged changes;
  the CI `pre-commit` job skips it, because a CI checkout stages nothing. In CI, secrets are scanned by TruffleHog
  (`secret-scan.yml`: every pull request, every push to `main`, and a weekly scan of the full history that reports verified findings only) and by
  detect-secrets (all files, in the `pre-commit` job). Pull requests are also scanned by the GitGuardian GitHub App.

**Accepting an advisory.** If an advisory has no fix or does not apply, add an `[[ignore]]` entry with an `id`, a
`reason` and an `expires` date to `.github/pip-audit-ignore.toml`; the header of that file has the exact format.
`scripts/pip_audit_ignore.py` fails the build once the date has passed, so every accepted advisory is reviewed again.
