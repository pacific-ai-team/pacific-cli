# Dependency license gate

The dependency-licenses job fails when a PR adds or upgrades a package without a
verified permissive license. It compares Git trees on pull requests and merge groups. It does not install packages. Other workflows can run concurrently.

Require the `dependency-licenses` check in branch rules after the workflow lands.

Run locally from the repository root with Python 3.12.

```sh
python3 -I -m unittest discover -s .github/licenses -p 'test_policy.py'
python3 -I .github/licenses/policy.py "$(git merge-base origin/main HEAD)" HEAD
```

- The baseline is the PR base. Unchanged versions are grandfathered, including
  existing debt. Removing a package is fine. Changing its source or integrity
  also triggers review.
- The scanner checks npm, pnpm v9, Go, uv, Poetry and Cargo lock entries, including transitive
  and development packages. Direct requirements and constraints must be pinned.
  Only dependencies recorded in these files are inventoried. Keep lockfiles
  current and use frozen installs. Manifest dependency edits require a matching
  lockfile edit.
- Public package coordinates (ecosystem, name, version) go to Google's deps.dev.
  Missing licenses, lookup failures, unrecognized sources and unsupported
  licenses block the check. Retry transient failures. Replace restricted
  packages or request a reviewed policy change with evidence.
- See `ALLOWED` for the list. An SPDX OR needs a permitted branch. Choose that
  branch when using the package. Every AND term and each separately reported
  license must pass. GPL, AGPL, LGPL, MPL, SSPL and proprietary licenses are
  excluded. npm lockfile declarations are checked in addition to registry data.
- A secondary check flags common new inline package installs in Dockerfiles,
  Makefiles, shell scripts and workflows for review. It is heuristic. It cannot
  inventory arbitrary scripts, base images, copied binaries, unrecorded
  transitive packages, vendored code or local developer installs.
