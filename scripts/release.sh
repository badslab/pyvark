#!/usr/bin/env bash
#
# Release machinery for pyvark behind `make ship`, `make ship-dry`,
# `make publish`, `make bump` and `make check-credentials`.
#
# Usage:  scripts/release.sh COMMAND [ARG]
#
#   ship          the whole release, in the order below
#   preflight     step 1 alone (tree, branch, sync, tag, versions, PyPI)
#   credentials   step 2 alone, shows whether the TestPyPI and PyPI tokens
#                 exist; only the PyPI one is required unless TESTPYPI=1
#   test          step 3 alone, the offline test suite
#   build         step 4 alone, clean build and artifact checks
#   publish       finishes a ship that tagged and pushed but did not get the
#                 files onto PyPI, then checks the install from PyPI
#   verify INDEX  installs pyvark==VERSION from INDEX (testpypi or pypi) in a
#                 throwaway uv environment and prints AnthiveClient.API_TARGET
#   bump LEVEL    writes the next patch, minor or major version into every
#                 file that holds it, adds a CHANGELOG heading and commits
#
# The order of `ship`, and why:
#   1. Preflight. Refuse on a dirty tree, a branch other than main, main out
#      of sync with origin/main, version strings that disagree, or a version
#      PyPI already has. An existing tag vX.Y.Z (local, on origin or both)
#      is refused too, unless the release can be resumed (see below).
#   2. Credentials. A token for PyPI must be present, and with TESTPYPI=1
#      one for TestPyPI as well. Only presence is shown, never a value.
#   3. Tests.
#   4. Build. Clean build/, dist/ and *.egg-info, uv build, twine check; the
#      wheel and the sdist must carry the expected version.
#   5. Only with TESTPYPI=1: upload to TestPyPI and install from it. A
#      metadata error stops the release here, before any tag exists. When
#      TestPyPI already has the version (an earlier attempt), only the
#      install is checked. Without TESTPYPI=1 (the default) this step is
#      skipped with a note.
#   6. Tag vX.Y.Z, push main and the tag (origin pushes to every mirror),
#      upload to PyPI and install from it. The tag goes out before the PyPI
#      upload so that every PyPI release has a tag; if the PyPI upload then
#      fails, `make ship` again resumes the tagged release (or `make
#      publish` finishes it).
#   7. Summary.
#
# Resuming a tagged but unpublished release. When tag vX.Y.Z already exists
# and PyPI answers 404 for X.Y.Z, ship resumes that release instead of
# refusing, provided that
#   - the local tag and the one on origin (where both exist) name the same
#     commit,
#   - that commit is HEAD, or an ancestor of HEAD where every file changed
#     since the tag (git diff --name-only TAG HEAD) is release tooling
#     (resume_allowlist below) and the version files are unchanged.
# A resumed ship runs steps 1 to 5 as usual (step 5 only with TESTPYPI=1),
# but step 4 builds from the tagged commit (git archive into a temporary
# directory) so that the uploaded files match the tag exactly. Step 6 creates no tag; it pushes
# main, plus the tag when it exists here, and uploads to PyPI. A tag on any
# other commit, or other changes since the tag, still means 'make bump'.
#
# DRY=1 runs steps 1 to 4 and prints what it would upload, tag and push.
# In a dry run a missing token or an unreleased CHANGELOG heading is
# reported at the end (exit 1) instead of stopping the build.
#
# Environment:
#   DRY=1               dry run (see above)
#   TESTPYPI=1          use TestPyPI: require its token and run step 5.
#                       Off by default; `make ship TESTPYPI=1` passes it on.
#   TESTPYPI_TOKEN      TestPyPI API token, instead of ~/.pypirc [testpypi]
#   PYPI_TOKEN          PyPI API token, instead of ~/.pypirc [pypi];
#                       UV_PUBLISH_TOKEN is used when PYPI_TOKEN is unset
#   VERIFY_TRIES        install attempts per index (default 6)
#   VERIFY_WAIT         seconds between attempts (default 30)
#   VERIFY_PYTHON       Python for the install check (default 3.11)
#   TWINE               twine command (default: uvx with a pinned twine)

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

package_name=pyvark
import_name=vark
twine_command="${TWINE:-uvx --from twine==7.0.0 twine}"
verify_tries="${VERIFY_TRIES:-6}"
verify_wait="${VERIFY_WAIT:-30}"
verify_python="${VERIFY_PYTHON:-3.11}"
dry_run="${DRY:-0}"
use_testpypi="${TESTPYPI:-0}"
[ "$use_testpypi" = 1 ] || use_testpypi=0
testpypi_simple=https://test.pypi.org/simple/
pypi_simple=https://pypi.org/simple/
version_files=(pyproject.toml vark/__init__.py vark/client.py uv.lock)

# Files that may change between an existing tag and HEAD for ship to resume
# that tag's release (shell glob patterns, matched against git diff paths).
resume_allowlist=(
    scripts/release.sh
    scripts/next-version.sh
    Makefile
    RELEASING.md
    'tests/test_release*.py'
)

# Set by preflight when an existing tag is being resumed.
resume=0
tag_commit=""       # the commit the tag names
tag_is_local=0      # the tag exists in this clone
tag_on_origin=0     # the tag exists on origin

# Problems that stop a real ship but only get reported at the end of a dry
# run (they do not affect the build).
deferred_blockers=()

say()  { printf '==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
die()  { printf 'refusing to ship: %s\n' "$*" >&2; exit 1; }

block_or_defer() {
    if [ "$dry_run" = 1 ]; then
        printf '    WOULD REFUSE: %s\n' "$1" >&2
        deferred_blockers+=("$1")
    else
        die "$1"
    fi
}

project_version() {
    local found
    found=$(sed -n 's/^version = "\([^"]*\)"$/\1/p' pyproject.toml)
    [ -n "$found" ] || { echo "no version line in pyproject.toml" >&2; exit 1; }
    [ "$(printf '%s\n' "$found" | wc -l)" = 1 ] || { echo "more than one version line in pyproject.toml" >&2; exit 1; }
    printf '%s' "$found"
}

version="$(project_version)"
tag="v$version"
wheel_file="dist/${package_name}-${version}-py3-none-any.whl"
sdist_file="dist/${package_name}-${version}.tar.gz"

# HTTP status of PyPI's (or TestPyPI's) JSON page for this release:
# 200 when the version is there, 404 when it is not.
release_status() {
    local host="$1"
    curl -s -o /dev/null -w '%{http_code}' --max-time 20 \
        "https://${host}/pypi/${package_name}/${version}/json" || echo 000
}

# ---------------------------------------------------------------------------
# Step 1
# ---------------------------------------------------------------------------
check_versions_agree() {
    local file found
    for file in vark/__init__.py vark/client.py; do
        found=$(sed -n 's/^__version__ = "\([^"]*\)"$/\1/p' "$file")
        [ "$found" = "$version" ] || die "$file has __version__ '$found', pyproject.toml has '$version' (run make bump, or fix by hand)"
    done
    found=$(grep -A1 -x 'name = "pyvark"' uv.lock | sed -n 's/^version = "\([^"]*\)"$/\1/p')
    [ "$found" = "$version" ] || die "uv.lock has pyvark '$found', pyproject.toml has '$version' (run uv lock)"
    note "version $version in ${version_files[*]}"
}

check_changelog() {
    local heading
    heading=$(grep -m1 -E "^## ${version//./\\.}([^0-9]|$)" CHANGELOG.md || true)
    if [ -z "$heading" ]; then
        block_or_defer "CHANGELOG.md has no '## $version' heading"
    elif printf '%s' "$heading" | grep -qi 'unreleased'; then
        block_or_defer "CHANGELOG.md still says '$heading'; put the release date in it (## $version ($(date +%F))), commit and push"
    else
        note "CHANGELOG: $heading"
    fi
}

preflight() {
    say "step 1: preflight for $package_name $version"
    local branch
    branch=$(git symbolic-ref --quiet --short HEAD || echo "(detached)")
    [ "$branch" = main ] || die "on branch $branch, releases come from main"

    if [ -n "$(git status --porcelain)" ]; then
        git status --short >&2
        die "working tree is dirty"
    fi

    git fetch --quiet origin
    local head_sha remote_sha ahead behind
    head_sha=$(git rev-parse HEAD)
    remote_sha=$(git rev-parse origin/main)
    if [ "$head_sha" != "$remote_sha" ]; then
        ahead=$(git rev-list --count origin/main..HEAD)
        behind=$(git rev-list --count HEAD..origin/main)
        die "main is $ahead ahead and $behind behind origin/main; push or pull first"
    fi
    note "main at ${head_sha:0:7}, same as origin/main"

    check_existing_tag "$head_sha"

    check_versions_agree
    check_changelog

    case "$(release_status pypi.org)" in
        404) note "PyPI has no $package_name $version yet" ;;
        200) die "PyPI already has $package_name $version; PyPI never takes a version twice, run 'make bump'" ;;
        *)   die "could not ask PyPI whether $package_name $version exists" ;;
    esac
}

# The commit tag vX.Y.Z names on origin (the peeled ^{} line for an
# annotated tag), or nothing when origin has no such tag.
origin_tag_commit() {
    git ls-remote --tags origin | awk -v plain="refs/tags/$tag" -v peeled="refs/tags/$tag^{}" '
        $2 == plain  { plain_sha = $1 }
        $2 == peeled { peeled_sha = $1 }
        END { if (peeled_sha != "") print peeled_sha; else if (plain_sha != "") print plain_sha }'
}

# Is this path release tooling (resume_allowlist)?
is_release_tooling() {
    local path="$1" pattern
    for pattern in "${resume_allowlist[@]}"; do
        # shellcheck disable=SC2053
        [[ "$path" == $pattern ]] && return 0
    done
    return 1
}

# No tag vX.Y.Z: a normal ship. A tag that can be resumed (see the header):
# sets resume=1 and tag_commit. Anything else: refuse.
check_existing_tag() {
    local head_sha="$1" local_sha="" origin_sha=""
    if git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null; then
        tag_is_local=1
        local_sha=$(git rev-parse "$tag^{commit}")
    fi
    origin_sha=$(origin_tag_commit)
    if [ -n "$origin_sha" ]; then tag_on_origin=1; fi
    if [ "$tag_is_local" = 0 ] && [ "$tag_on_origin" = 0 ]; then
        note "no tag $tag yet"
        return 0
    fi

    # A tag can only be resumed while PyPI lacks the version.
    case "$(release_status pypi.org)" in
        404) ;;
        200)
            if [ "$tag_is_local" = 1 ]; then
                die "tag $tag already exists; run 'make bump' for the next version"
            fi
            die "tag $tag exists on origin but not here; fetch the tags and run 'make bump'"
            ;;
        *) die "tag $tag exists and could not ask PyPI whether $package_name $version exists" ;;
    esac

    if [ -n "$local_sha" ] && [ -n "$origin_sha" ] && [ "$local_sha" != "$origin_sha" ]; then
        die "tag $tag names ${local_sha:0:7} here but ${origin_sha:0:7} on origin; sort out the tags by hand, or run 'make bump'"
    fi
    tag_commit="${local_sha:-$origin_sha}"
    local where
    if [ "$tag_is_local" = 1 ] && [ "$tag_on_origin" = 1 ]; then where="here and on origin"
    elif [ "$tag_is_local" = 1 ]; then where="here only, not on origin"
    else where="on origin only, not here"; fi

    if [ "$tag_commit" != "$head_sha" ]; then
        git cat-file -e "${tag_commit}^{commit}" 2>/dev/null \
            || die "tag $tag on origin names ${tag_commit:0:7}, which this clone does not have; run 'make bump'"
        git merge-base --is-ancestor "$tag_commit" "$head_sha" \
            || die "tag $tag already exists on ${tag_commit:0:7}, which is not an ancestor of HEAD; run 'make bump' for the next version"
        if ! git diff --quiet "$tag_commit" "$head_sha" -- "${version_files[@]}"; then
            die "tag $tag already exists on ${tag_commit:0:7} and the version files changed since; run 'make bump' for the next version"
        fi
        local changed_path
        local -a other_changes=()
        while IFS= read -r changed_path; do
            is_release_tooling "$changed_path" || other_changes+=("$changed_path")
        done < <(git diff --name-only "$tag_commit" "$head_sha")
        if [ "${#other_changes[@]}" -gt 0 ]; then
            die "tag $tag already exists on ${tag_commit:0:7} and HEAD changes more than release tooling since then (${other_changes[*]}); run 'make bump' for the next version"
        fi
    fi

    resume=1
    say "RESUMING the already-tagged release $tag: the tag exists ($where) and PyPI has no $package_name $version"
    note "tag $tag names ${tag_commit:0:7}"
    if [ "$tag_commit" = "$head_sha" ]; then
        note "HEAD is the tagged commit"
    else
        note "HEAD is $(git rev-list --count "$tag_commit..$head_sha") commit(s) past the tag, changing only release tooling:"
        git diff --name-only "$tag_commit" "$head_sha" | sed 's/^/      /'
    fi
    note "the build uses the tagged commit, no new tag is created"
}

# ---------------------------------------------------------------------------
# Step 2. Prints which sources hold a token, never a token.
# credentials [show]: with TESTPYPI=1 both tokens are required. Without it
# only the PyPI token is; TestPyPI is left out, or with "show" (make
# check-credentials) listed without failing.
# ---------------------------------------------------------------------------
credentials() {
    local testpypi_mode=off
    if [ "$use_testpypi" = 1 ]; then testpypi_mode=required
    elif [ "${1:-}" = show ]; then testpypi_mode=show; fi
    say "step 2: PyPI credentials (presence only)"
    local report status=0
    report=$(python3 - "$testpypi_mode" <<'PYEOF'
import configparser
import os
import stat
import sys

pypirc_path = os.path.expanduser("~/.pypirc")
parser = configparser.ConfigParser(interpolation=None)
pypirc_exists = os.path.isfile(pypirc_path)
if pypirc_exists:
    try:
        parser.read(pypirc_path)
    except configparser.Error:
        print("FAIL ~/.pypirc does not parse as an ini file")
        sys.exit(1)
    mode = stat.S_IMODE(os.stat(pypirc_path).st_mode)
    if mode & 0o077:
        print(f"WARN ~/.pypirc is readable by others (mode {oct(mode)}); chmod 600 ~/.pypirc")

# twine reads only the sections named in [distutils] index-servers, when
# that list exists.
listed_servers = None
if parser.has_option("distutils", "index-servers"):
    listed_servers = parser.get("distutils", "index-servers").split()


def pypirc_token(section: str) -> bool:
    if not parser.has_section(section):
        return False
    if listed_servers is not None and section not in listed_servers:
        return False
    password = parser.get(section, "password", fallback="").strip()
    return bool(password)


def present(flag: bool) -> str:
    return "present" if flag else "absent"


testpypi_mode = sys.argv[1]  # required, show or off
failed = False
if os.environ.get("TWINE_PASSWORD") or os.environ.get("TWINE_USERNAME"):
    print("FAIL TWINE_PASSWORD or TWINE_USERNAME is set. twine would use it for "
          "both TestPyPI and PyPI, which need different tokens. Unset it and use "
          "~/.pypirc or TESTPYPI_TOKEN and PYPI_TOKEN.")
    failed = True

stages = [
    ("TestPyPI", "testpypi", ["TESTPYPI_TOKEN"]),
    ("PyPI", "pypi", ["PYPI_TOKEN", "UV_PUBLISH_TOKEN"]),
]
print(f"  ~/.pypirc {'present' if pypirc_exists else 'absent'}")
for label, section, env_names in stages:
    required = section != "testpypi" or testpypi_mode == "required"
    if section == "testpypi" and testpypi_mode == "off":
        print("  -- TestPyPI is off, its token is not checked (TESTPYPI=1 turns it on)")
        continue
    # A problem with an optional token is shown, but does not fail.
    problem = "FAIL" if required else "  --"
    off_note = "" if required else " (TestPyPI is off, so this does not matter unless TESTPYPI=1)"
    env_hits = [name for name in env_names if os.environ.get(name)]
    in_pypirc = pypirc_token(section)
    if not in_pypirc and parser.has_section(section) and listed_servers is not None \
            and section not in listed_servers:
        parts = [f"[{section}] ignored, not in [distutils] index-servers"]
    else:
        parts = [f"[{section}] password {present(in_pypirc)}"]
    parts += [f"{name} {present(bool(os.environ.get(name)))}" for name in env_names]
    source = env_hits[0] if env_hits else (f"~/.pypirc [{section}]" if in_pypirc else None)
    if source is None:
        print(f"{problem} {label}: no token ({', '.join(parts)}){off_note}")
        failed = failed or required
        continue
    token = os.environ[env_hits[0]] if env_hits else parser.get(section, "password").strip()
    well_formed = token.startswith("pypi-") and not any(char.isspace() for char in token)
    if well_formed:
        print(f"  ok {label}: token from {source}, starts with pypi- ({', '.join(parts)})")
    else:
        print(f"{problem} {label}: token from {source} does not start with pypi- or holds "
              f"spaces, e.g. a comment after it ({', '.join(parts)}){off_note}")
        failed = failed or required
sys.exit(1 if failed else 0)
PYEOF
) || status=$?
    printf '%s\n' "$report" | sed 's/^/    /'
    if [ "$status" != 0 ]; then
        if [ "$use_testpypi" = 1 ]; then
            block_or_defer "the TestPyPI and PyPI credentials are not usable (see above and RELEASING.md)"
        else
            block_or_defer "the PyPI credentials are not usable (see above and RELEASING.md)"
        fi
    fi
    note "PyPI cannot check an upload token without an upload; a wrong token shows up at the upload itself"
}

# ---------------------------------------------------------------------------
# Step 3
# ---------------------------------------------------------------------------
run_tests() {
    say "step 3: tests"
    uv run --locked --extra dev python -m pytest -q || die "tests failed"
}

# ---------------------------------------------------------------------------
# Step 4
# ---------------------------------------------------------------------------
# build [COMMIT]: without COMMIT, builds the working tree. With COMMIT,
# exports that commit (git archive) into a temporary directory and builds
# there, so the files match the commit exactly; dist/ still ends up here.
build() {
    local source_commit="${1:-}"
    say "step 4: build"
    rm -rf build dist ./*.egg-info
    if [ -n "$source_commit" ]; then
        local source_dir
        source_dir=$(mktemp -d)
        note "building from $tag (${source_commit:0:7}), exported with git archive"
        git archive --format=tar "$source_commit" | tar -x -C "$source_dir" \
            || { rm -rf "$source_dir"; die "could not export ${source_commit:0:7}"; }
        (cd "$source_dir" && uv build --no-sources --quiet --out-dir "$repo_root/dist") \
            || { rm -rf "$source_dir"; die "uv build of ${source_commit:0:7} failed"; }
        rm -rf "$source_dir"
    else
        uv build --no-sources --quiet || die "uv build failed"
    fi
    check_dist
    # shellcheck disable=SC2086
    $twine_command check --strict "$wheel_file" "$sdist_file" || die "twine check failed"
}

check_dist() {
    python3 - "$version" "$wheel_file" "$sdist_file" "$package_name" "$import_name" <<'PYEOF' || die "the built artifacts do not match version $version"
import glob
import re
import sys
import tarfile
import zipfile

version, wheel_path, sdist_path, package_name, import_name = sys.argv[1:]
problems = []
built = sorted(glob.glob("dist/*"))
if built != sorted([wheel_path, sdist_path]):
    problems.append(f"dist/ holds {built}, expected exactly {wheel_path} and {sdist_path}")
else:
    dist_info = f"{package_name}-{version}.dist-info"
    with zipfile.ZipFile(wheel_path) as wheel:
        metadata = wheel.read(f"{dist_info}/METADATA").decode()
        names = wheel.namelist()
        top_level = wheel.read(f"{dist_info}/top_level.txt").decode().split() \
            if f"{dist_info}/top_level.txt" in names else [import_name]
        init_source = wheel.read(f"{import_name}/__init__.py").decode()
    if f"\nVersion: {version}\n" not in metadata:
        problems.append("wheel METADATA has another Version")
    if f"\nName: {package_name}\n" not in metadata:
        problems.append("wheel METADATA has another Name")
    if top_level != [import_name]:
        problems.append(f"wheel top_level.txt is {top_level}, expected [{import_name!r}]")
    if not re.search(rf'^__version__ = "{re.escape(version)}"$', init_source, re.M):
        problems.append(f"{import_name}/__init__.py in the wheel has another __version__")
    with tarfile.open(sdist_path) as sdist:
        pkg_info = sdist.extractfile(f"{package_name}-{version}/PKG-INFO").read().decode()
        sdist_names = sdist.getnames()
    if f"\nVersion: {version}\n" not in pkg_info:
        problems.append("sdist PKG-INFO has another Version")
    if f"{package_name}-{version}/CHANGELOG.md" not in sdist_names:
        problems.append("sdist lacks CHANGELOG.md")
    print(f"    wheel: {len(names)} files, sdist: {len(sdist_names)} entries, version {version}")
for problem in problems:
    print(f"    PROBLEM {problem}", file=sys.stderr)
sys.exit(1 if problems else 0)
PYEOF
    local artifact
    for artifact in "$wheel_file" "$sdist_file"; do
        note "$(sha256sum "$artifact" | cut -c1-16)  $(du -h "$artifact" | cut -f1)  $artifact"
    done
}

# ---------------------------------------------------------------------------
# Uploads and install checks
# ---------------------------------------------------------------------------
# upload testpypi|pypi: twine upload of the two artifacts. A per-stage token
# from the environment goes to this one twine call only.
upload() {
    local repository="$1" token_name="" token=""
    case "$repository" in
        testpypi) if [ -n "${TESTPYPI_TOKEN:-}" ]; then token_name=TESTPYPI_TOKEN; fi ;;
        pypi)     if [ -n "${PYPI_TOKEN:-}" ]; then token_name=PYPI_TOKEN
                  elif [ -n "${UV_PUBLISH_TOKEN:-}" ]; then token_name=UV_PUBLISH_TOKEN; fi ;;
        *) echo "unknown repository $repository" >&2; exit 2 ;;
    esac
    local -a extra=()
    if [ "$repository" = testpypi ]; then extra=(--skip-existing); fi
    if [ -n "$token_name" ]; then
        token="${!token_name}"
        note "token from \$$token_name"
        # shellcheck disable=SC2086
        TWINE_USERNAME=__token__ TWINE_PASSWORD="$token" \
            $twine_command upload --non-interactive --repository "$repository" "${extra[@]}" "$wheel_file" "$sdist_file"
    else
        note "token from ~/.pypirc [$repository]"
        # shellcheck disable=SC2086
        $twine_command upload --non-interactive --repository "$repository" "${extra[@]}" "$wheel_file" "$sdist_file"
    fi
}

# verify testpypi|pypi: install pyvark==VERSION in a throwaway uv
# environment. `uv run --with` cannot tie one package to one index, and with
# --extra-index-url uv would take pyvark from PyPI (where older versions
# exist) and never look at TestPyPI. So the check runs as a PEP 723 script
# that pins pyvark to the index under test; requests comes from PyPI.
verify() {
    local repository="$1" index_url
    case "$repository" in
        testpypi) index_url="$testpypi_simple" ;;
        pypi)     index_url="$pypi_simple" ;;
        *) echo "unknown repository $repository" >&2; exit 2 ;;
    esac
    local work_dir
    work_dir=$(mktemp -d)
    cat > "$work_dir/check_install.py" <<PYEOF
# /// script
# requires-python = ">=3.9"
# dependencies = ["${package_name}==${version}"]
#
# [[tool.uv.index]]
# name = "release-index"
# url = "${index_url}"
# explicit = true
#
# [tool.uv.sources]
# ${package_name} = { index = "release-index" }
# ///
import importlib.metadata
import vark
from vark import AnthiveClient

installed = importlib.metadata.version("${package_name}")
assert installed == "${version}", f"installed ${package_name} {installed}"
assert vark.__version__ == "${version}", f"vark.__version__ {vark.__version__}"
assert "${repo_root}" not in vark.__file__, f"imported from the checkout: {vark.__file__}"
print(f"${package_name} {installed} API_TARGET={AnthiveClient.API_TARGET}")
PYEOF
    local attempt output
    for attempt in $(seq 1 "$verify_tries"); do
        if output=$(cd "$work_dir" && uv run --quiet --no-config --no-project \
                --python "$verify_python" --refresh-package "$package_name" \
                check_install.py 2>&1); then
            note "installed from $index_url with Python $verify_python: $output"
            rm -rf "$work_dir"
            return 0
        fi
        note "attempt $attempt/$verify_tries: $package_name $version not installable from $index_url yet"
        if [ "$attempt" -lt "$verify_tries" ]; then sleep "$verify_wait"; fi
    done
    rm -rf "$work_dir"
    printf '%s\n' "$output" | tail -n 15 >&2
    return 1
}

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
dry_summary() {
    local head_sha push_urls
    head_sha=$(git rev-parse --short HEAD)
    push_urls=$(git remote get-url --push --all origin | tr '\n' ' ')
    echo
    say "dry run: a real ship would now"
    if [ "$resume" = 1 ]; then
        note "RESUME the already-tagged release $tag (on ${tag_commit:0:7}); the files above were built from the tag"
    fi
    if [ "$use_testpypi" = 1 ]; then
        case "$(release_status test.pypi.org)" in
            200) note "TestPyPI already has $version: skip the TestPyPI upload and only install $package_name==$version from TestPyPI" ;;
            *)   note "upload $wheel_file and $sdist_file to TestPyPI and install $package_name==$version from it" ;;
        esac
    else
        note "skip TestPyPI (off; TESTPYPI=1 turns it on)"
    fi
    if [ "$resume" = 1 ]; then
        note "create no tag ($tag exists)"
        note "$(push_command) (push URLs: $push_urls)"
    else
        note "create the annotated tag $tag on $head_sha"
        note "git push origin main $tag (push URLs: $push_urls)"
    fi
    note "upload the same two files to PyPI and install $package_name==$version from it"
    if [ "${#deferred_blockers[@]}" -gt 0 ]; then
        echo
        say "a real ship would refuse:"
        local blocker
        for blocker in "${deferred_blockers[@]}"; do note "- $blocker"; done
        exit 1
    fi
    note "nothing uploaded, tagged or pushed"
}

# The push of a resumed release: main, plus the tag when it exists here.
# Pushing a tag the remote already has is a no-op, so the tag also reaches
# a mirror that missed it.
push_command() {
    if [ "$tag_is_local" = 1 ]; then
        printf 'git push origin main %s' "$tag"
    else
        printf 'git push origin main (the tag is on origin only, so it is not pushed from here)'
    fi
}

ship() {
    [ "$dry_run" = 1 ] && say "DRY RUN: nothing is uploaded, tagged or pushed"
    preflight
    credentials
    run_tests
    if [ "$resume" = 1 ]; then
        build "$tag_commit"
    else
        build
    fi
    if [ "$dry_run" = 1 ]; then
        dry_summary
        return 0
    fi

    if [ "$use_testpypi" = 1 ]; then
        say "step 5: TestPyPI"
        local not_yet="nothing is tagged"
        if [ "$resume" = 1 ]; then not_yet="nothing went to PyPI"; fi
        if [ "$(release_status test.pypi.org)" = 200 ]; then
            note "TestPyPI already has $version (an earlier attempt); no upload, only the install check of that copy"
        else
            upload testpypi || die "TestPyPI upload failed; $not_yet"
        fi
        verify testpypi || die "$package_name $version does not install from TestPyPI; $not_yet. TestPyPI keeps the upload, so a fix needs 'make bump'"
    else
        say "step 5: TestPyPI skipped, it is off (make ship TESTPYPI=1 turns it on)"
    fi

    if [ "$resume" = 1 ]; then
        say "step 6: push, PyPI (resuming $tag, no new tag)"
        note "$tag already names ${tag_commit:0:7}"
        if [ "$tag_is_local" = 1 ]; then
            git push origin main "$tag" || {
                echo "push failed; fix it (git push origin main $tag) and run 'make ship' again" >&2
                exit 1
            }
        else
            git push origin main || {
                echo "push failed; fix it (git push origin main) and run 'make ship' again" >&2
                exit 1
            }
        fi
    else
        say "step 6: tag, push, PyPI"
        git tag -a "$tag" -m "release $version"
        tag_commit=$(git rev-parse HEAD)
        note "tagged $tag on ${tag_commit:0:7}"
        git push origin main "$tag" || {
            echo "push failed: $tag is tagged here but maybe not on every mirror." >&2
            echo "fix the push (git push origin main $tag), then run 'make ship' again" >&2
            exit 1
        }
    fi
    upload pypi || {
        echo "PyPI upload failed after $tag was pushed; fix the token or the network and run 'make ship' again (it resumes $tag) or 'make publish'" >&2
        exit 1
    }
    verify pypi || {
        echo "$package_name $version is uploaded but did not install from PyPI within the retries; check with 'scripts/release.sh verify pypi'" >&2
        exit 1
    }

    echo
    say "shipped $package_name $version"
    note "tag $tag on ${tag_commit:0:7}, pushed to $(git remote get-url --push --all origin | tr '\n' ' ')"
    note "https://pypi.org/project/$package_name/$version/"
    note "next: make bump LEVEL=patch|minor|major when work on the next version starts"
}

publish() {
    say "publish $package_name $version to PyPI (resume)"
    local head_sha
    head_sha=$(git rev-parse HEAD)
    git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null || die "no tag $tag; use make ship"
    [ "$(git rev-parse "$tag^{commit}")" = "$head_sha" ] || die "HEAD is not at $tag; check out $tag first"
    [ -n "$(git ls-remote --tags origin "refs/tags/$tag")" ] || die "$tag is not on origin; git push origin main $tag first"
    case "$(release_status pypi.org)" in
        200) note "PyPI already has $version; only checking the install" ;;
        404)
            if [ -f "$wheel_file" ] && [ -f "$sdist_file" ]; then
                note "uploading the files in dist/ (the ones make ship built)"
                check_dist
            else
                [ -z "$(git status --porcelain)" ] || die "dist/ is gone and the tree is dirty"
                note "dist/ is gone; rebuilding from $tag"
                build
            fi
            credentials
            upload pypi || die "PyPI upload failed"
            ;;
        *) die "could not ask PyPI whether $package_name $version exists" ;;
    esac
    verify pypi || die "$package_name $version did not install from PyPI within the retries"
    say "published $package_name $version"
}

bump() {
    local level="${1:-patch}" next
    next=$("$repo_root/scripts/next-version.sh" "$version" "$level")
    local dirty
    dirty=$(git status --porcelain -- "${version_files[@]}" CHANGELOG.md)
    [ -z "$dirty" ] || { echo "$dirty" >&2; echo "refusing to bump: uncommitted changes in the version files" >&2; exit 1; }
    if ! git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null; then
        echo "note: $version was never tagged; bumping skips it as a release"
    fi
    python3 - "$version" "$next" <<'PYEOF'
import re
import sys
from pathlib import Path

current, following = sys.argv[1:]
edits = [
    ("pyproject.toml", rf'^version = "{re.escape(current)}"$', f'version = "{following}"'),
    ("vark/__init__.py", rf'^__version__ = "{re.escape(current)}"$', f'__version__ = "{following}"'),
    ("vark/client.py", rf'^__version__ = "{re.escape(current)}"$', f'__version__ = "{following}"'),
    # uv.lock records the project's own version; `uv run --locked` fails
    # when it disagrees with pyproject.toml.
    ("uv.lock", rf'^(name = "pyvark"\nversion = )"{re.escape(current)}"$', rf'\g<1>"{following}"'),
]
for path, pattern, replacement in edits:
    text = Path(path).read_text()
    new_text, count = re.subn(pattern, replacement, text, flags=re.M)
    if count != 1:
        sys.exit(f"{path}: expected one version line for {current}, found {count}")
    Path(path).write_text(new_text)

changelog = Path("CHANGELOG.md")
text = changelog.read_text()
if not re.search(rf"^## {re.escape(following)}\b", text, re.M):
    first_heading = re.search(r"^## ", text, re.M)
    position = first_heading.start() if first_heading else len(text)
    text = text[:position] + f"## {following} (unreleased)\n\n" + text[position:]
    changelog.write_text(text)
PYEOF
    if ! uv lock --locked --quiet; then
        echo "uv.lock does not match pyproject.toml after the bump; nothing committed." >&2
        echo "undo with: git checkout -- ${version_files[*]} CHANGELOG.md" >&2
        exit 1
    fi
    git add -- "${version_files[@]}" CHANGELOG.md
    git commit -q -m "bump version to $next" -- "${version_files[@]}" CHANGELOG.md
    echo "$version -> $next (committed, not pushed)"
}

command="${1:-}"
case "$command" in
    ship)        ship ;;
    preflight)   preflight ;;
    credentials) dry_run=0; credentials show; note "credentials ok" ;;
    test)        run_tests ;;
    build)       build ;;
    publish)     publish ;;
    verify)      verify "${2:?verify needs testpypi or pypi}" ;;
    bump)        bump "${2:-patch}" ;;
    version)     echo "$version" ;;
    *) sed -n '3,20p' "$0" >&2; exit 2 ;;
esac
