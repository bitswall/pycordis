# Design: plugin marketplace and languages

Status: approved on 2026-12-24. All four steps are built. The list repository is not published yet.

## Goal

Users find, install, update and remove plugins with one command. Third parties
can offer plugins, and also marketplaces of their own.

## Decided

- A marketplace is a plugin. The project's own one is built in and active by default.
- Several marketplaces can be active at once. If two offer the same plugin, `install` asks which one to use.
- The built-in marketplace reads a list in the public repository `pycordis-market`. Its address is an option, so it can also be a local file.
- An author joins the list by a request on GitHub, approved once per plugin. New versions then appear by themselves. The list can block a plugin or a version.
- The first version has a service and commands. A web page follows later and uses the same service.
- `install` asks for confirmation unless `--yes` is given.
- `install` adds the plugin to `cordis.yml` with comments, unless `--no-config` is given.
- Installed plugins are written with their exact version to `requirements.txt` next to `cordis.yml`.

## Packages

| Package | Task |
| --- | --- |
| `pycordis-package-manager` | service `std:package_manager`: installs, updates and removes packages, one operation at a time, and restores the previous state after a failure. Ported from upstream. |
| `pycordis-market` | service `std:market`: asks all marketplaces, and runs the commands `pycordis plugin …` |
| `pycordis-market-official` | the built-in marketplace |
| `pycordis-i18n` | service `std:i18n`: the language plugin, built after the others |

## Commands

| Command | Effect |
| --- | --- |
| `plugin search [words]` | lists matching plugins and their marketplace |
| `plugin info <name>` | shows author, versions, source and required packages |
| `plugin install <name>` | shows what will be installed, asks, installs, adds the entry |
| `plugin update [name]` | updates one plugin, or all of them after asking |
| `plugin remove <name>` | removes the entries first, then the package |
| `plugin list` | lists the installed plugins, and warns of blocked versions |

## One entry of the list

```yaml
# name of the package on PyPI
- package: pycordis-example
  # who answers for the plugin
  author: Example Author
  # short description in each language
  description:
    # English text
    en: Says hello
    # Chinese text
    zh: 打招呼
  # versions that must not be installed
  blocked: ["0.1.3"]
```

Versions, source and Python requirements come from PyPI, so they are never out of date.

## Third-party marketplaces

- A marketplace plugin registers an object with two methods: `search(words)` and `get(name)`. It returns descriptions only. Asking, installing and undoing stay in our code.
- The commands run outside the application, so marketplaces are not entries of `cordis.yml`. They are listed in `market.yml` next to it, which `install` writes when the plugin is a marketplace. The same file can turn off the built-in one.

## Calls made by the builder

- Packages that must be built from source are allowed by default, as decided on 2026-12-24. Building runs code of the package, so the commands ask first. `--no-source` refuses them.
- A plugin brings its own commented example entry, which `install` copies into `cordis.yml`. It never comes from the list.
- `pip` is used, or `uv` in a project with a `uv.lock`.
- If the list cannot be reached, the last downloaded copy is used, with a warning that shows its age.
- Blocked versions are refused by `install` and `update`. A running application is not stopped.

## Languages

- The language is taken from the system, unless an option in the config file or `--lang` forces it.
- Each plugin carries its language packs, `locales/en.yml` and `locales/zh.yml`. Missing texts fall back to English.
- A separate plugin can add a language for other plugins.
- Translated first: the help and the messages of all commands. Internal errors and comments stay in English.

## Not included

Web page, user accounts, ratings, payment, signatures, and running plugins in isolation. A plugin still has all rights of the user who runs it.

## Order of work

1. Package manager.
2. Market service, commands and built-in marketplace, tested with a local list and a local package index. No test uses the internet.
3. Template of the `pycordis-market` repository, prepared locally only.
4. Language plugin, then the translation of the commands.
