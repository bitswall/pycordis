# Publishing a version

All packages have the same version and are published together. A published version
can never be changed or uploaded again, only withdrawn.

## Before the first release

1. Create an account on [PyPI](https://pypi.org/account/register/) and turn on two-factor authentication.
2. On GitHub, open Settings → Environments of the repository, and create the environment `pypi`:
   - add yourself under "Required reviewers", so that nothing is published without your approval;
   - under "Deployment branches", allow only `main`.
3. On PyPI, create an API token for the entire account, and store it on GitHub as the secret `PYPI_API_TOKEN` **of the environment `pypi`**. Never put it in a file or a chat.

The token is only needed once. PyPI lets an account prepare three new projects
at a time for publishing without a password, and there are seventeen.

## Each release

1. Set the version in `__version__` of every package. A person decides about a new major version.
2. In `docs/CHANGELOG.md`, remove "(unreleased)" from the title, and enter the publisher and the date, such as `2027-01-31`.
3. Push to `main`, and wait until the tests pass.
4. On GitHub, open Actions → release → Run workflow, and enter the version. Without "Publish to PyPI", everything is only built and checked; the files can be downloaded from the page of the run.
5. Run it again with "Publish to PyPI", and approve the last part when GitHub asks.

An interrupted upload can be started again; files that are already there are skipped.

## After the first release

1. For each project on PyPI, open Publishing and add a GitHub publisher: owner `bitswall`, repository `pycordis`, workflow `release.yml`, environment `pypi`.
2. Delete the token on PyPI, and the secret on GitHub. Later releases need no password.
3. Publish the list of plugins, see [market-official.md](packages/market-official.md#publishing-the-list).

## Building on your own computer

```
python -m pip install -r scripts/requirements.txt
python scripts/build_packages.py
```

The files are written to `dist`. Nothing is uploaded.
