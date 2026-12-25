# pycordis-market-official

The built-in marketplace. It offers the plugins of a list that a person approves,
and takes their versions from PyPI. Not part of upstream.

> The public repository with the list does not exist yet. Until then, `search` reports that the list cannot be reached. See [Publishing the list](#publishing-the-list).

| Option | Meaning |
| --- | --- |
| `name` | name of the marketplace, `official` by default |
| `url` | address of the list, or the path of a local file |
| `index` | address of the JSON interface of PyPI |
| `cache_dir` | directory for the last copy of the list, by default in the cache of the user |
| `timeout` | seconds to wait for a server, 15 by default |

- Addresses must use HTTPS, except on the same computer.
- Without a connection, the last copy of the list is used, with a warning that shows its age.
- Offered are final versions that suit the running Python, and are neither withdrawn nor blocked.
- An entry with a mistake is skipped with a warning.

## Publishing the list

[`templates/pycordis-market`](../../templates/pycordis-market) contains the whole
repository: an empty list, guides in English and Chinese, a form for requests, and
a check that runs for each request.

1. Publish `pycordis` on PyPI first. The check only accepts packages that require it, and authors need it.
2. Copy the content of the directory, including `.github`, to a new directory outside of this repository.
3. Choose a licence, and add it as `LICENSE`.
4. Create the public repository `bitswall/pycordis-market` on GitHub with the branch `main`, and push the files. For another address, change `DEFAULT_URL` in `official.py`.
5. In the settings of the repository, protect `main`: require a pull request, an approval, and the check `list`.

The check runs the approved script on the proposed list, with read access only. It
never runs files of a request.

## The list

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
  # versions that must not be installed: a version, a range such as "<1.2", or "*" for all
  blocked: ["0.1.3"]
```

To try a list before it is published, set `url` to its path in `market.yml` of a project:

```yaml
# the built-in marketplace with a local list
- id: market-official
  # its component
  name: pycordis_market_official
  # options of the marketplace
  config:
    # path of the list
    url: ./plugins.yml
```
