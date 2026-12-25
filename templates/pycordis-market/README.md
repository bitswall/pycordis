# pycordis-market

[中文](README.zh.md)

The list of plugins in the built-in marketplace of [pycordis](https://github.com/bitswall/pycordis).
`pycordis plugin search` reads [`plugins.yml`](plugins.yml).

> A plugin can do anything that the user who runs it can. Being listed means that a person has looked at it once. It is no guarantee, and later versions are not reviewed.

## Add your plugin

1. Publish it on PyPI. It must require `pycordis`, or a package whose name starts with `pycordis-`.
2. Add an entry to `plugins.yml`, in alphabetical order, with a comment for every line. Copy this example:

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
```

3. Open a pull request. A check runs by itself, then a person decides.

This is needed once. New versions on PyPI appear by themselves.

To run the check yourself:

```
python -m pip install -r scripts/requirements.txt
python scripts/check_list.py plugins.yml
```

## Report a harmful plugin

Open an issue with the name of the package, the version, and what it does. Versions
can be blocked, so that nobody can install them from here:

- `blocked: ["0.1.3"]` for one version
- `blocked: ["<1.2"]` for a range
- `blocked: ["*"]` for the whole plugin

Always write versions in quotes. Copies that are already installed keep running, but `pycordis plugin list` warns about them.

## For reviewers

The check only looks at the form of an entry, and whether the package exists. Before approving, verify that

- the request comes from the maintainer of the package, for example because the source repository linked on PyPI belongs to the same account;
- the name does not imitate another package;
- the package on PyPI matches the source code, and the code does what the description says;
- the request changes nothing but its own entry.

Block a harmful plugin with `"*"` instead of deleting its entry, since only a listed plugin can be blocked.
