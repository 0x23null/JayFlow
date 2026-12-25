# Contributing

Welcome! JayFlow is a developing Windows desktop agent. Read [AGENTS.md](AGENTS.md),
[project context](docs/PROJECT_CONTEXT.md) and [roadmap](docs/ROADMAP.md) before
working. The same rules apply to humans and AI coding agents.

1. Open/pick a scoped issue and coordinate with existing PRs.
2. Branch from main (`git switch -c agent/<task>`), or use a separate worktree.
3. Make the smallest relevant change. Do not commit personal keys, screen
   contents, user logs, auth config, runtime binaries or build outputs.
4. Run `scripts/check.sh` (Linux/macOS) or `scripts/check.ps1` (Windows).
5. Use descriptive conventional commits and open a PR. Include observed tests,
   OS and limitations. Native desktop behavior must be tested on Windows;
   specify if unavailable.
6. Maintainer reviews and merges. Public repo does not grant arbitrary
   write permission; forks and PRs are the default.

If you find a credential leak or safety issue, do not post the secret or
exploit in a public issue. Use a private report/security advisory with the
maintainer. Preserve upstream Freefall and font/runtime license notices.
Public source visibility is not a new license grant for JayFlow additions;
the upstream source is licensed under its own MIT license.

See the roadmap for priorities and do not work around consent/safety checks.
