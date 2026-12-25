# Cordis的Python实现
请先阅读README.zh.md

## 参考资料
docs目录下的文档
https://deepseek-harness.github.io/deepseek-harness/reference/cordis-primer

## 编程要求
**目录结构，文件名称，函数名称，参数设置，包括文档说明文件，尽量和原版cordis保持一致。**
原版仓库目录在https://github.com/cordiverse/cordis

所有的函数和类必须要有注释，
所有变量，参数首次出现的地方必须要求有注释说明
yaml中的每一行必须要求有注释

程序采用Python 3.12+ 可以同时支持传统的GIL和最新的Free Thread

跟踪最新的cordis变化，当主分支更新时可以通过git action直接发布到pypi，文件完成后可以直接打包成pypi进行发布

web页面需要支持多用户，多语言。

## Ai编程要求
项目采用多Agents并行设计，支持最新的AI特性，比如skill和mcp，方便ai客户端的接入
需要安装的MCP
https://github.com/DeusData/codebase-memory-mcp

skill:
mattpocock/skills grill-me

### 工作流程分工
多个skill的功能有重叠，每个阶段只使用下表指定的skill，避免流程冲突

| 阶段 | 使用的skill | 来源 |
|---|---|---|
| 架构设计，术语表 | `/grill-with-docs` | mattpocock/skills |
| 审查架构方案 | `/plan-eng-review` | gstack |
| 制定实施计划，编码，测试，调试 | Superpowers（`writing-plans`，`test-driven-development`，`systematic-debugging`等） | obra/superpowers |
| 合并前的代码审查 | `/review` | gstack |

- 设计阶段用`/grill-with-docs`代替Superpowers的`brainstorming`
- 合并前的审查用gstack的`/review`代替Superpowers的`requesting-code-review`
- 用户明确指定其他skill时，以用户的指定为准

### Project Agent
是项目的Project Manger，控制项目的整体规划，多agents协调和进度更新

### Challenge Agents
在重大节点，针对架构设计，技术栈选择，修改方案等各种重要时刻保持进行警惕，需要提供和其他agents不同，但合理的挑战意见和建议

### Coding Agent
进行编码工作，此处可以使用多个子agents并行完成工作

### Documetation Agent
编程的时候作为文档工程师，要同步更新相关的文档文件，特别时规范整体框架，使用使用手册

### Version Agent
版本采用major.minor.micro三段式发布。major默认从0开始，这个编号只能由人工更新，程序可以根据需要自动更新minor.micro编号
版本要说明发布人，发布时间以及更新内容
每个版本做了哪些更新和改变，按照时间排序，最近的放在最前面

