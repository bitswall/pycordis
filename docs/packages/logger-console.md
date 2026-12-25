# pycordis-logger-console

Prints the messages of [`std:logger`](logger.md) to the standard output. Ported from upstream `packages/logger-console`.

| Option | Meaning |
| --- | --- |
| `colors` | `0` none, `1` 16 colors, `2` or `3` 256 colors; detected by default, respecting `NO_COLOR` and `FORCE_COLOR` |
| `max_length` | length beyond which a line is truncated, 10240 by default |
| `levels` | highest level by logger name, such as `{default: 2, http: 3}` |
| `show_time` | format for `time.strftime()`, `"%Y-%m-%d %H:%M:%S "` by default; empty to omit the time |
| `show_diff` | append the time since the previous message |
| `label` | layout of the names: `width`, `margin`, and `align` (`left` or `right`) |

Unlike upstream, which has a template language of its own, `show_time` uses the
format of Python, and shows the time of the message rather than of printing it.
