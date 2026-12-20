# pyvark, the Python client of the Anthive REST API
#
#   make test                     offline test suite
#   make build                    clean, build and check dist/
#   make clean                    remove build/, dist/ and *.egg-info
#   make show-version             current version and the next one
#   make bump [LEVEL=minor]       next version, committed locally
#   make check-credentials        are the TestPyPI and PyPI tokens there
#   make ship-dry                 steps 1 to 4 of a release, nothing uploaded
#   make ship                     the release: tag, push, PyPI
#   make ship TESTPYPI=1          the same with a TestPyPI upload first
#   make publish                  finish a ship whose PyPI upload failed
#
# The release logic lives in scripts/release.sh; its header lists the order
# of the steps and the environment variables it reads. RELEASING.md is the
# guide.

# Bump level for `make bump`: patch (default), minor or major.
LEVEL ?= patch

# DRY=1 turns `make ship` into `make ship-dry`.
DRY ?= 0

# TESTPYPI=1 (here or in the environment) makes ship, ship-dry and
# check-credentials require the TestPyPI token, and ship upload to TestPyPI
# and check the install from it before tagging. Off by default.
TESTPYPI ?= 0

VERSION := $(shell sed -n 's/^version = "\([^"]*\)"$$/\1/p' pyproject.toml)

.PHONY: test build clean show-version bump check-credentials ship ship-dry publish

# Runs the test suite in the locked dev environment (uv.lock, extra "dev").
# Reads vark/ and tests/; writes nothing outside .venv. Integration tests
# run only when ANTHIVE_TEST_URL is set.
test:
	scripts/release.sh test

# Reads pyproject.toml and vark/; writes dist/pyvark-$(VERSION).tar.gz and
# dist/pyvark-$(VERSION)-py3-none-any.whl after removing build/, dist/ and
# *.egg-info, then checks both with twine and against $(VERSION).
build:
	scripts/release.sh build

# Removes build/, dist/ and *.egg-info. Touches nothing tracked by git.
clean:
	rm -rf build dist ./*.egg-info

# Reads pyproject.toml and prints the version a ship would release and the
# version `make bump LEVEL=...` would set.
show-version:
	@echo "pyproject.toml:   $(VERSION)"
	@echo "make ship would release v$(VERSION)"
	@echo "make bump LEVEL=$(LEVEL) would set $$(scripts/next-version.sh $(VERSION) $(LEVEL))"

# Reads the version from pyproject.toml; writes the next one (LEVEL=patch,
# minor or major) into pyproject.toml, vark/__init__.py, vark/client.py and
# uv.lock, adds a "## X.Y.Z (unreleased)" heading to CHANGELOG.md and
# commits those five files. Does not push.
bump:
	scripts/release.sh bump $(LEVEL)

# Reads ~/.pypirc and TESTPYPI_TOKEN, PYPI_TOKEN, UV_PUBLISH_TOKEN,
# TWINE_PASSWORD from the environment; prints only whether each token is
# present. Exits 1 when PyPI has no token, or TestPyPI has none and
# TESTPYPI=1.
check-credentials:
	TESTPYPI=$(TESTPYPI) scripts/release.sh credentials

# Steps 1 to 4 of `make ship`: preflight, credential check, tests, build.
# Reads the git state, pyproject.toml and the PyPI JSON API; writes dist/.
# Prints what a real ship would upload, tag and push. Uploads nothing,
# creates no tag, pushes nothing. Exits 1 when a real ship would refuse.
ship-dry:
	DRY=1 TESTPYPI=$(TESTPYPI) scripts/release.sh ship

# The release. Reads a clean main in sync with origin/main, pyproject.toml,
# CHANGELOG.md and the PyPI token. Writes dist/, creates the annotated tag
# v$(VERSION), runs `git push origin main v$(VERSION)` (every mirror),
# uploads dist/ to PyPI and checks that install. With TESTPYPI=1 it first
# uploads dist/ to TestPyPI and checks the install from there. DRY=1 stops
# after the build.
# When v$(VERSION) is already tagged (on HEAD, or on an ancestor with only
# release tooling changed since) and PyPI lacks $(VERSION), it resumes that
# release: builds from the tag, creates no tag, pushes, uploads to PyPI.
ship:
	DRY=$(DRY) TESTPYPI=$(TESTPYPI) scripts/release.sh ship

# Finishes a ship that pushed tag v$(VERSION) but did not get the files onto
# PyPI. Reads the tag at HEAD and dist/ (rebuilt from the tag when missing);
# uploads to PyPI unless PyPI already has the version, then checks the
# install from PyPI.
publish:
	scripts/release.sh publish
