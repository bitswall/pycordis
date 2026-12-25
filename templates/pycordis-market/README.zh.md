# pycordis-market

[English](README.md)

[pycordis](https://github.com/bitswall/pycordis) 内置插件市场的插件列表。
`pycordis plugin search` 命令读取 [`plugins.yml`](plugins.yml)。

> 插件能做运行它的用户能做的任何事。被收录只表示有人查看过一次，并不是保证，之后的新版本也不会再审核。

## 添加你的插件

1. 将插件发布到 PyPI。它必须依赖 `pycordis`，或名称以 `pycordis-` 开头的包。
2. 按字母顺序在 `plugins.yml` 中添加条目，每一行都要有注释。可以复制这个示例：

```yaml
# PyPI 上的包名
- package: pycordis-example
  # 插件的负责人
  author: Example Author
  # 各语言的简短说明
  description:
    # 英文说明
    en: Says hello
    # 中文说明
    zh: 打招呼
```

3. 提交 Pull Request。系统会先自动检查，再由人工决定是否收录。

只需申请一次。以后在 PyPI 发布的新版本会自动出现。

自行运行检查：

```
python -m pip install -r scripts/requirements.txt
python scripts/check_list.py plugins.yml
```

## 举报有害插件

请提交 Issue，写明包名、版本和它的行为。版本可以被屏蔽，屏蔽后无法从这里安装：

- `blocked: ["0.1.3"]` 屏蔽一个版本
- `blocked: ["<1.2"]` 屏蔽一个范围
- `blocked: ["*"]` 屏蔽整个插件

版本号必须加引号。已安装的插件会继续运行，但 `pycordis plugin list` 会发出警告。

## 审核者须知

自动检查只检查条目的格式以及包是否存在。批准之前请确认：

- 申请来自该包的维护者，例如 PyPI 上链接的源代码仓库属于同一账号；
- 名称没有仿冒其他包；
- PyPI 上的包与源代码一致，且代码的行为与说明相符；
- 该申请只修改了自己的条目。

对有害插件请用 `"*"` 屏蔽，不要删除条目，因为只有列表中的插件才能被屏蔽。
