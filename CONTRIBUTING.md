# Contributing

Thank you for helping. This page holds what you need to get a change merged. Be kind and professional in issues
and reviews; harassment is not accepted.

## Before you start

- **Bug:** search the [issues](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues), then open one with
  the bug report form. Remove tokens, passwords, addresses and personal data from logs.
- **Security problem:** do not open an issue. Follow [SECURITY.md](SECURITY.md).
- **New feature or larger change:** check the [roadmap](docs_v2/roadmap/README.md) and open an issue first. Work
  starts from a roadmap item, and that item is the contract for the change.

## Set up

You need Python 3.12 or newer, Git and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/dhirmadi/SocialMediaPythonPublisher.git   # or your fork
cd SocialMediaPythonPublisher
make setup-dev      # dependencies, pre-commit hooks, and .env from dotenv.v2.example
```

Put test credentials in `.env`, never production ones. The settings are described in
[CONFIGURATION.md](docs_v2/05_Configuration/CONFIGURATION.md).

```bash
make preview-v2                                        # dry run: publishes nothing, changes nothing
uv run uvicorn publisher_v2.web.app:app --reload       # web UI on http://localhost:8000
```

Auth0 is the only admin login. Without Auth0 settings, the admin actions in the web UI answer 503.

## Make the change

1. Create a branch from `main`, for example `fix/short-description`.
2. Write a failing test in `publisher_v2/tests/` first, then the code that makes it pass.
3. Work in `publisher_v2/` and `docs_v2/` only. `code_v1/` and `docs_v1/` are archived.
4. Update the documents that your change makes untrue.

The coding standards and the rules that are never broken (no secrets in code or logs, preview without side effects,
web login rules that are not weakened) are in [AGENTS.md](AGENTS.md). They apply to people and to coding
agents.

## Check it

```bash
make format         # ruff: format and fix
make lint           # ruff: check
make type-check     # mypy
make test           # pytest with coverage
make check          # all of the above, plus the pre-commit hooks
```

- CI fails below 85% coverage for the whole suite. For one file, use `make test-cov-file FILE=<path>`.
- Tests may not reach the network, and a warning fails the test. Use a fake for storage, OpenAI, Telegram and email.
- The browser tests are separate: `uv run playwright install chromium` once, then
  `uv run pytest -m e2e -p no:randomly`.
- When a test fails, find out whether the test or the code is wrong before you change either.

## Open the pull request

- Keep it small and about one thing. Fill in the template and link the issue, with `Closes #123` if it resolves one.
- Write commit messages in the imperative mood and say why the change is needed.
- A new dependency, or a change to login or security rules, needs agreement in the issue first.
- All checks must be green. The maintainer reviews and merges.

## License

By contributing, you agree that your contribution is licensed under the license of this project, GPL-3.0-or-later
(see [LICENSE](LICENSE)).
