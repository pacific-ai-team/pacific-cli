# Releasing pacific-cli

A release is a version tag. Pushing `vX.Y.Z` runs the `release` workflow
(`.github/workflows/release.yml`), which tests, builds and publishes
`pacific-cli` to [PyPI](https://pypi.org/project/pacific-cli/). PyPI trusts
that workflow directly (trusted publishing), so no API token is stored
anywhere.

## Cut a release

1. **Pick the version.** Semantic versioning, while the CLI is `0.x`:
   - a fix: bump the patch (`0.1.0` → `0.1.1`);
   - a new command or option, or a change to an existing one: bump the minor
     (`0.1.1` → `0.2.0`).

   PyPI never accepts a version twice, even after it is deleted, so a version
   number is spent once a tag for it is pushed.

2. **Bump it** in `pyproject.toml`, refresh the lock, and open a pull request:

   ```bash
   uv version 0.1.1          # writes pyproject.toml
   uv lock
   git switch -c release-0.1.1
   git commit -am "Release 0.1.1"
   git push -u origin release-0.1.1
   ```

3. **Merge it once CI is green** (tests on Linux and macOS, Python 3.12 and
   3.13, plus lint, types and a build check).

4. **Tag the merged commit on `main` and push the tag:**

   ```bash
   git switch main && git pull
   git tag -a v0.1.1 -m "pacific-cli 0.1.1"
   git push origin v0.1.1
   ```

   Or on GitHub: **Releases → Draft a new release**, type `v0.1.1` under
   *Choose a tag* ("Create new tag on publish"), target `main`, and
   **Publish release**. Either way starts the workflow.

5. **Approve the publish** if the `pypi` environment has required reviewers:
   open the run under **Actions → release** and click **Review deployments**.

6. **Check it landed:**

   ```bash
   uv tool install --refresh pacific-cli==0.1.1
   pacific --help
   ```

   and that <https://pypi.org/project/pacific-cli/> shows the new version.

The workflow refuses a tag that does not match `pyproject.toml`'s version, and
publishes nothing if the tests or the build fail. A refused tag spends no
version: delete it (`git push origin :refs/tags/v0.1.1`), fix, and tag again.

## Before a release that follows a server API change

The contract tests hold the CLI's models to `openapi/public_api_openapi.json`,
the part of the server's public API document the CLI calls. When the server's
public API has changed, refresh it from the server's
`docs/api/public_api_openapi.json` and run the tests:

```bash
python scripts/trim_openapi.py path/to/public_api_openapi.json
uv run pytest
```

A failing contract test names the field, enum member or response shape the
CLI no longer agrees with; fix the model, then release.

## A bad release

PyPI does not let a version be replaced. To steer people off one:

1. **Yank it** on PyPI: *Manage project → Releases → the version → Options →
   Yank*. Installs that do not pin it skip it; pinned installs still work.
2. **Release the fix** as the next patch version.

## How publishing is set up

Only needed if it has to be rebuilt, such as for a new repository or a moved
project.

- **PyPI**, under the project's *Manage → Publishing* (or *Account →
  Publishing* for a project not created yet), a GitHub trusted publisher:

  | Field | Value |
  | --- | --- |
  | Owner | `pacific-ai-team` |
  | Repository name | `pacific-cli` |
  | Workflow name | `release.yml` |
  | Environment name | `pypi` |

- **GitHub**, under *Settings → Environments*, an environment named `pypi`.
  Add required reviewers there to make every publish wait for approval.

The workflow file's name, the environment's name and the repository must
match the PyPI entry exactly, or PyPI refuses the upload.
