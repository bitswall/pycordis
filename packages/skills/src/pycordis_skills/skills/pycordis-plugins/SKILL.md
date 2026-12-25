---
name: pycordis-plugins
description: Use when writing, changing, testing or debugging a plugin, component or service for pycordis (the Python implementation of Cordis), when editing the cordis.yml of an application, or when a component stays "pending", an entry fails to load, or a listener or task survives a reload.
license: MIT
---

# Writing pycordis plugins

A pycordis application is a tree of **components**, listed in `cordis.yml`. Each one can be
started, stopped and replaced while the application runs. Therefore everything a component
does to the outside must go through its context `ctx`, which reverts it when the component stops.

## Rules

1. **Register through `ctx`.** Services, listeners, tools and child components are reverted by themselves. Wrap everything else, such as tasks, threads, files and connections, in `ctx.effect(setup)`, where `setup` returns the function that reverts it.
2. **Declare services in `inject`.** The component starts when all of them are there, and stops when one leaves. Reading an undeclared service raises an error. For an optional service, use `ctx.inject(["name"], function)`: the function runs whenever the service is there.
3. **No work on import.** The module only defines things. Work starts in the component.
4. **Options come from `cordis.yml`.** Validate them with `Config`, which also adds the defaults. Read secrets from the environment there: `key: !!py env.get('WEATHER_KEY')`.
5. **Never block the event loop.** Use `async` libraries, or `await asyncio.to_thread(...)`. Other threads must not call `ctx` directly.
6. **Texts for people** are in `locales/en.yml` and `locales/zh.yml`, with the same keys in both.
7. **Every line of YAML has a comment**, in the line above it.

## Example: a complete plugin

It provides the service `weather`, keeps its reports up to date, offers a tool and a skill
to AI programs, and is tested. Leave out the parts that you do not need.

`src/pycordis_weather/__init__.py`:

```python
"""Weather reports for pycordis applications."""

import asyncio
from pathlib import Path

from pycordis import Result, Service
from pycordis_i18n import Pack

__version__ = "0.1.0"
TEXTS = Pack(__file__)


class WeatherSchema:
    """Validates the options and adds the defaults."""

    @staticmethod
    def validate(value):
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        options = {"interval": 600, **(value or {})}
        issues = [{"message": f'unknown key "{key}"', "path": (key,)} for key in options if key != "interval"]
        if not isinstance(options["interval"], (int, float)) or options["interval"] <= 0:
            issues.append({"message": "interval must be a number above 0", "path": ("interval",)})
        return Result(issues=issues) if issues else Result(options)


class Weather(Service):
    """Provides `ctx.weather`. Option: `interval`, seconds between two updates."""

    # Without `inject`, it starts at once.
    Config = WeatherSchema

    def __init__(self, ctx, config):
        super().__init__(ctx, "weather")
        self.interval = config["interval"]
        self.degrees = {}
        self.t = TEXTS.bind(ctx)
        # The task is cancelled when the component stops.
        ctx.effect(self._start, "weather updates")
        # Optional services: these parts exist only while the service does.
        ctx.inject(["std:tools"], self._offer_tool)
        ctx.inject(["std:skills"], lambda ctx: ctx.std.skills.add(Path(__file__).with_name("skills")))

    def _start(self):
        task = asyncio.create_task(self._update())
        return task.cancel

    async def _update(self):
        while True:
            self.degrees = {"Bern": 21}  # ask a real weather service here
            await asyncio.sleep(self.interval)

    def report(self, city):
        """Return the weather of a city as a text."""
        if city not in self.degrees:
            return self.t("unknown", city=city)
        return self.t("report", city=city, degrees=self.degrees[city])

    def _offer_tool(self, ctx):
        @ctx.std.tools.tool(read_only=True)
        async def weather_now(city: str) -> str:
            """Return the current weather of a city.

            Args:
                city: name of the city in English.
            """
            return self.report(city)


# The component that `name: pycordis_weather` refers to.
default = Weather
```

`src/pycordis_weather/entry.yml`:

```yaml
# weather reports
- id: weather
  # the component of the package pycordis-weather
  name: pycordis_weather
  # options of the service
  config:
    # seconds between two updates
    interval: 600
```

`src/pycordis_weather/locales/en.yml`:

```yaml
# weather of a city
report: "{city}: {degrees} °C"
# a city without a report
unknown: "There is no report for {city}."
```

`src/pycordis_weather/locales/zh.yml`:

```yaml
# weather of a city
report: "{city}：{degrees} °C"
# a city without a report
unknown: "没有 {city} 的天气报告。"
```

`src/pycordis_weather/skills/weather-reports/SKILL.md`:

```markdown
---
name: weather-reports
description: Use when the user asks about the current weather and the tool weather_now is available.
---

Call `weather_now` with the English name of the city. Say so if there is no report, and do not guess.
```

`pyproject.toml`:

```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "pycordis-weather"
description = "Weather reports for pycordis applications"
requires-python = ">=3.12"
# everything that the code imports
dependencies = ["pycordis>=0.1.0", "pycordis-i18n>=0.1.0"]
dynamic = ["version"]

[tool.setuptools.dynamic]
version = { attr = "pycordis_weather.__version__" }

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
# files that are not Python code are missing in the package without this
pycordis_weather = ["entry.yml", "locales/*.yml", "skills/**/*"]
```

`tests/test_weather.py`:

```python
"""Tests of the weather plugin."""

import asyncio

import pytest
from pycordis import Context, ValidationError
from pycordis_tools import Tools
from pycordis_weather import Weather


def test_tool_and_cleanup():
    async def main():
        root = Context()
        await root.use(Tools)
        # `use()` returns the handle of the running component; awaiting it returns the service
        fiber = root.use(Weather, {"interval": 60})
        await fiber
        await asyncio.sleep(0)  # let the first update run
        call = await root["std:tools"].call("weather_now", {"city": "Bern"})
        assert "21" in call.result
        # nothing may be left behind
        await fiber.dispose()
        assert root["std:tools"].list() == [] and root.get("weather") is None

    asyncio.run(main())


@pytest.mark.parametrize("config", [{"interval": 0}, {"intervall": 5}, []])
def test_wrong_options(config):
    async def main():
        with pytest.raises(ValidationError):
            await Context().use(Weather, config)

    asyncio.run(main())
```

Run it with `pip install -e .` and `python -m pytest`, and in an application by adding the entry
to `cordis.yml` and starting `pycordis run`.

## Other forms

- A component may be a function: `def default(ctx, config)`, with `default.inject = [...]` if it needs services.
- A file of the project needs no package: `name: ./components.py:Greeter`.
- Listen with `ctx.on("event", function)`, and emit with `ctx.emit("event", value)`.
- `name: module:Component` selects another component of a module.

## Tools for AI programs

- Start the name with that of the plugin. Every parameter needs a type, and the docstring is what the AI reads.
- `read_only=True` is a promise that nothing changes. An AI may use other tools only with permission.
- Every call is answered within 15 seconds. For longer work, use `background=True`, and tell the step with `report_progress("downloading")` from `pycordis_tools`.
- Raise `ToolError` for a message that the caller should see. Add `pycordis-tools` to the dependencies if you import it.

## If something does not work

| Symptom | Usual reason |
| --- | --- |
| the component stays `pending` | a service in `inject` is missing: its entry is absent, disabled or failed |
| `AttributeError` when reading `ctx.name` | the service is not in `inject` |
| something survives a stop or reload | it was not registered through `ctx`, see rule 1 |
| works from the source, but not after `pip install` | the file is missing in `package-data` |
| a text shows its key | the key is missing in `locales/en.yml`, or a value such as `yes` needs quotes |
| the entry is refused | unknown key, or a missing `id`; the message names the line |

With the connection `pycordis mcp`, the tools `app_components` and `app_log` show the state, the
missing services, and the errors of a running application.

## More

- [Components, effects and services](https://github.com/bitswall/pycordis/blob/main/docs/packages/core.md)
- [Entries and expressions in `cordis.yml`](https://github.com/bitswall/pycordis/blob/main/docs/packages/include.md)
- [Tools](https://github.com/bitswall/pycordis/blob/main/docs/packages/tools.md), [skills](https://github.com/bitswall/pycordis/blob/main/docs/packages/skills.md) and [texts](https://github.com/bitswall/pycordis/blob/main/docs/packages/i18n.md)
- [Plugins in a marketplace](https://github.com/bitswall/pycordis/blob/main/docs/packages/market.md)
