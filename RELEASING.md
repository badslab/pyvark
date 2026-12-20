# Releasing pyvark to PyPI

The package is published as **`pyvark`** on PyPI; users import it as **`vark`**.

## Short version

```bash
make ship-dry     # checks, tests and build; uploads nothing
make ship         # tag, push to every mirror, PyPI
```

TestPyPI is off by default. `make ship TESTPYPI=1` (or `TESTPYPI=1` in the
environment) uploads to TestPyPI and checks the install from there before
anything is tagged, and then needs a TestPyPI token as well.

Before that, the version in `pyproject.toml` must be the one to release,
its `CHANGELOG.md` heading must carry the release date instead of
`(unreleased)`, and that commit must be pushed. After a release, `make bump`
starts the next version.

## One-time setup

1. **PyPI account.** Register at https://pypi.org/account/register/.
   A TestPyPI account (https://test.pypi.org/account/register/) is only
   needed for `TESTPYPI=1`. The two are separate sites with separate
   accounts and separate tokens.

2. **2FA.** PyPI and TestPyPI require it for upload accounts; set it up
   under the account settings before issuing a token.

3. **API tokens.** Create one at https://pypi.org/manage/account/token/,
   and for `TESTPYPI=1` one at https://test.pypi.org/manage/account/token/.
   A token can be scoped to project **pyvark** only once that project
   exists on the site; for a first upload the scope has to be "Entire
   account", which you then replace by a project-scoped token after the
   upload.

4. **Store the tokens** in `~/.pypirc`:

   ```ini
   [pypi]
   username = __token__
   password = pypi-AgEIcHlwa...

   [testpypi]
   repository = https://test.pypi.org/legacy/
   username = __token__
   password = pypi-AgENdGVzdC5w...
   ```

   Put the full token, including the `pypi-` prefix, on the `password`
   line and nothing else after it. Lock the file down with
   `chmod 600 ~/.pypirc`. The `[testpypi]` section is optional and only
   used with `TESTPYPI=1`. If `~/.pypirc` has a `[distutils]` section with
   `index-servers`, `pypi` must be in that list, and `testpypi` too when
   you use TestPyPI, because twine ignores the sections it does not name.

   Instead of `~/.pypirc` you can export `TESTPYPI_TOKEN` and `PYPI_TOKEN`
   (`UV_PUBLISH_TOKEN` is used for PyPI when `PYPI_TOKEN` is unset).
   `make ship` hands each one to its own twine call. Do not set
   `TWINE_PASSWORD` or `TWINE_USERNAME`: twine would use them for both
   sites, and `make ship` refuses to start while they are set.

5. **Check** with `make check-credentials`. It shows, for each site,
   where a token was found and whether it starts with `pypi-`, and never
   prints a token. A missing TestPyPI token only fails the check with
   `make check-credentials TESTPYPI=1`. PyPI offers no way to test an
   upload token without uploading, so a revoked or mistyped token only
   shows up at the upload.

## Git remotes and the KU Leuven GitLab mirror

Codeberg (`git@codeberg.org:mfiers/pyvark.git`) is the main repository.
`git@gitlab.kuleuven.be:bdslab/anthive/pyvark.git` and
`git@github.com:badslab/pyvark.git` mirror it, the same way anthive4 is
mirrored. In the maintainer checkout `origin` fetches from Codeberg and
has three push URLs (Codeberg, GitLab, GitHub), so a plain `git push`
updates all of them. `push.followTags` is on, so annotated release tags go
along. Separate `gitlab` and `github` remotes are there for checks
(`git ls-remote gitlab`). To set up another clone the same way:

```bash
git remote set-url --add --push origin git@codeberg.org:mfiers/pyvark.git
git remote set-url --add --push origin git@gitlab.kuleuven.be:bdslab/anthive/pyvark.git
git remote set-url --add --push origin git@github.com:badslab/pyvark.git
git remote add gitlab git@gitlab.kuleuven.be:bdslab/anthive/pyvark.git
git remote add github git@github.com:badslab/pyvark.git
git config push.followTags true
git remote set-head origin -d   # see the note below
```

Commits that reach Codeberg some other way (another clone, a pull
request merged on codeberg.org) only reach GitLab at the next push from
here. Catch up with:

```bash
git fetch origin && git push gitlab 'refs/remotes/origin/*:refs/heads/*' --follow-tags
```

GitLab refuses a branch called `HEAD` and then rejects the whole push,
so this glob only works without the local `refs/remotes/origin/HEAD`
symref. `git remote set-head origin -d` removes it; `git fetch` does not
bring it back.

## Release workflow with `make ship`

The targets are thin wrappers around `scripts/release.sh`, whose header
lists the same steps and every environment variable it reads.

```bash
git checkout main && git pull origin main
# set the date in the CHANGELOG heading, e.g. "## 0.15.0 (2027-01-12)"
git commit -m "0.15.0: release" -- CHANGELOG.md && git push
make ship-dry
make ship
make bump LEVEL=minor    # when work on the next version starts
```

`make ship` stops at the first failure. It runs, in this order:

1. **Preflight.** It refuses when the working tree is dirty, when the
   branch is not `main`, when `main` differs from `origin/main` after a
   fetch, when `pyproject.toml`, `vark/__init__.py`, `vark/client.py` and
   `uv.lock` disagree on the version, when the `CHANGELOG.md` heading for
   the version is missing or says `(unreleased)`, or when PyPI already has
   the version. An existing tag `vX.Y.Z` (here, on origin or both) is
   refused as well, unless the release can be resumed (see "Resuming a
   tagged release" below).
2. **Credentials.** A token for PyPI must be present (see the one-time
   setup). The TestPyPI token is not checked unless `TESTPYPI=1`, which
   requires it too. Only presence is shown.
3. **Tests.** `uv run --locked --extra dev python -m pytest -q`. The
   integration tests run only when `ANTHIVE_TEST_URL` is set.
4. **Build.** It removes `build/`, `dist/` and `*.egg-info`, runs
   `uv build --no-sources`, checks that `dist/` holds exactly the wheel and
   the sdist of this version with the right `Version`, `Name`,
   `top_level.txt` and `__version__`, and runs `twine check --strict`.
5. **TestPyPI, only with `TESTPYPI=1`.** By default this step is skipped
   with a one-line note. With `TESTPYPI=1` it uploads both files and
   installs `pyvark==X.Y.Z` from TestPyPI into a throwaway environment
   with Python 3.11, which must print `AnthiveClient.API_TARGET`. TestPyPI
   can lag behind an upload, so the install is tried up to 6 times, 30
   seconds apart (`VERIFY_TRIES`, `VERIFY_WAIT`). When TestPyPI already has
   the version from an earlier attempt, the upload is skipped and only the
   install is checked.
6. **Tag, push, PyPI.** It creates the annotated tag `vX.Y.Z`, runs
   `git push origin main vX.Y.Z` (every mirror), uploads the same two
   files to PyPI and installs `pyvark==X.Y.Z` from PyPI the same way.
7. **Summary.** Tag, commit, mirrors and the PyPI URL.

The order is deliberate. With `TESTPYPI=1` a metadata problem shows up on
TestPyPI, before any tag exists; without it, step 4 (`twine check
--strict` and the artifact checks) is the last check before the tag. The
tag is pushed before the PyPI upload, so every version on PyPI has a tag
on the mirrors.

`make ship-dry` (or `make ship DRY=1`) runs steps 1 to 4 and prints what it
would upload, tag and push, with or without TestPyPI as `TESTPYPI` says
(`make ship-dry TESTPYPI=1` previews the TestPyPI case). A missing token
or an `(unreleased)` heading does not stop the dry run; it is listed at
the end, and the dry run then exits with status 1.

### Resuming a tagged release

`make ship` also finishes a version that was tagged but never reached
PyPI, for instance a tag made and pushed by hand. When the tag `vX.Y.Z`
exists and PyPI answers 404 for `X.Y.Z`, ship prints that it is resuming
an already-tagged release and goes on, provided that

- the tag here and the tag on origin, where both exist, name the same
  commit;
- that commit is HEAD, or HEAD is a descendant of it and every file
  changed since the tag (`git diff --name-only vX.Y.Z HEAD`) is release
  tooling: `scripts/release.sh`, `scripts/next-version.sh`, `Makefile`,
  `RELEASING.md` or `tests/test_release*.py`. The version files must be
  unchanged.

It then runs steps 2 to 5 as usual (step 5 only with `TESTPYPI=1`),
except that step 4 exports the tagged commit with `git archive` and
builds there, so the files on PyPI match the tag exactly even when HEAD
carries newer release tooling. Step 6 creates no tag. It runs
`git push origin main vX.Y.Z` (or `git push origin main` when the tag
exists only on origin; pushing a tag a mirror already has changes
nothing), uploads to PyPI and checks the install.

A tag on a commit that is not HEAD or an ancestor of it, a tag that differs
between here and origin, any change outside the release tooling since the
tag, or a version PyPI already has still stops the ship; run
`make bump` and release the next version. `make ship-dry` reports the
resume case and what it would push and upload.

### When a ship stops halfway

- **Before step 5.** Nothing has left the machine. Fix the cause and run
  `make ship` again.
- **At step 5** (only with `TESTPYPI=1`). Nothing is tagged. TestPyPI
  keeps whatever it received and, like PyPI, never accepts the same file
  name twice. A rerun with the same version skips the upload and installs
  the copy already on TestPyPI. If the package itself needs a change,
  `make bump LEVEL=patch` and ship the next version.
- **The push in step 6 fails.** The tag exists here. Fix the remote and
  run `make ship` again; it resumes the tagged release and pushes the tag.
- **The PyPI upload in step 6 fails** (a wrong token, the network). The
  tag is pushed. Fix the cause and run `make ship` again, which resumes
  the release. `make publish` still works too: it checks that HEAD is at
  the tag and the tag is on origin, uploads the files still in `dist/`
  (the ones `make ship` built) unless PyPI already has the version, and
  installs from PyPI.

### Why the install check is a script and not `uv run --with`

`uv run --with pyvark==X.Y.Z --index-url https://test.pypi.org/simple/
--extra-index-url https://pypi.org/simple/` does not test TestPyPI. uv
gives the extra index priority, finds `pyvark` on PyPI (older versions
exist there) and never looks at TestPyPI. Making TestPyPI the main index
instead would let it serve `requests` too, and TestPyPI holds junk
uploads of common names. So `scripts/release.sh verify testpypi` writes a
small PEP 723 script that pins `pyvark` alone to the index under test
(`explicit = true`), takes everything else from PyPI, and runs it with
`uv run --no-project --no-config --python 3.11`. The check also fails when
`vark` is imported from the checkout instead of the installed wheel.

## Manual fallback

The same steps by hand, for when `make ship` cannot be used. Keep the
order.

```bash
# 1. main is what you want to publish, and it is pushed
git checkout main && git pull origin main
git status                       # clean
git tag -l vX.Y.Z                # empty

# 2. version X.Y.Z in pyproject.toml, vark/__init__.py, vark/client.py and
#    uv.lock, CHANGELOG heading with the date, committed and pushed

# 3. tests
uv run --locked --extra dev python -m pytest -q

# 4. clean, build, check
rm -rf build/ dist/ pyvark.egg-info/
uv build --no-sources
ls -la dist/                                          # wheel + sdist
unzip -p dist/pyvark-X.Y.Z-py3-none-any.whl \
        pyvark-X.Y.Z.dist-info/METADATA | head -40   # what PyPI will display
unzip -p dist/pyvark-X.Y.Z-py3-none-any.whl \
        pyvark-X.Y.Z.dist-info/top_level.txt         # must say vark
uvx --from twine==7.0.0 twine check --strict dist/*

# 5. optional: TestPyPI first, then check the install from it
uvx --from twine==7.0.0 twine upload --repository testpypi dist/*
scripts/release.sh verify testpypi

# 6. tag, push, PyPI, check the install from PyPI
git tag -a vX.Y.Z -m "release X.Y.Z"
git push origin main vX.Y.Z
uvx --from twine==7.0.0 twine upload --repository pypi dist/*
scripts/release.sh verify pypi
```

`scripts/release.sh verify` reads the version from `pyproject.toml`. The
plain check against PyPI, once the release is there, is:

```bash
uv run --quiet --with pyvark==X.Y.Z --no-project --python 3.11 \
       python -c "from vark import AnthiveClient; print(AnthiveClient.API_TARGET)"
```

(The `python -c` runs inside the uv environment; `uv run -c ...` does not
work, since `-c` is a Python flag and not a uv one.)

## Versioning

- Major releases (X.0.0) break `AnthiveClient`'s public surface.
- Minor releases (0.X.0) add endpoints, keyword arguments or return fields
  without breaking existing code.
- Patch releases (0.0.X) fix bugs or docs, or bump dependencies.

`make bump LEVEL=patch|minor|major` writes the next version into
`pyproject.toml`, `vark/__init__.py`, `vark/client.py` and `uv.lock`
(which records the project's own version, so `uv run --locked` fails
without it), adds a `## X.Y.Z (unreleased)` heading to `CHANGELOG.md`,
and commits those five files without pushing. `make show-version` prints the current and the next
version.

`API_TARGET` (the anthive REST API version this release was last verified
against) is informational, not a hard requirement. pyvark keeps working
against newer and slightly older anthive servers; it just may not surface
their newest options.

## PyPI name vs import name

`pyproject.toml` declares two separate things:

```toml
[project]
name = "pyvark"          # the PyPI distribution name, `pip install pyvark`

[tool.setuptools]
packages = ["vark"]      # the Python package name, `from vark import ...`
```

This is intentional. The Go `vark` CLI also lives at
`codeberg.org/mfiers/vark`, so the `py` prefix on PyPI avoids confusion
between the two tools. Once installed, the Python idiom
(`from vark import ...`) wins.

## Common pitfalls

- **README image paths must be absolute URLs** for PyPI to render them. The
  logo at the top of `README.md` uses
  `https://codeberg.org/mfiers/pyvark/raw/branch/main/doc/logo.png` so it
  renders on both Codeberg and PyPI.
- **PyPI does not allow re-uploading the same version.** If 0.1.0 is out
  and has a bug, release 0.1.1. The same holds for TestPyPI.
- **A version can be skipped.** 0.8.0 to 0.11.0, 0.12.1 and 0.13.0 never
  reached PyPI; that is fine, the next release simply has a higher number.
- The wheel's `top_level.txt` must contain `vark`. If it ever drifts to
  `pyvark`, `from vark import ...` breaks. `make build` checks it.
