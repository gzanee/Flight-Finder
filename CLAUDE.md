# Flight Finder

UI uses the Contrail design system 1.2.0 (https://github.com/gzanee/contrail-design-system, private; read it with `gh`). Layer: App.
Rules: AGENTS.md in that repo. Install/usage: INTEGRATE.md in that repo. Do not copy tokens or components; use the package.

- The package is `@contrail/web` (npm alias of `@gzanee/contrail-web`), served by Flask from `node_modules` at `/contrail/<file>`.
- Install with `NODE_AUTH_TOKEN="$(gh auth token)" npm ci`; never write the token to a file.
- Migration spec and acceptance criteria: `docs/contrail/spec.md`.
