"""Options of a running application."""

from __future__ import annotations

from typing import Any

from pycordis import Result
from pycordis_spec import validate_spec_config

# Seconds that an application may take to unload.
DEFAULT_EXIT_TIMEOUT = 10
# Seconds between two signs of life.
DEFAULT_HEARTBEAT_INTERVAL = 1
# Seconds before the first restart after a failure, and at most before any restart.
DEFAULT_RESTART_DELAY, DEFAULT_MAX_RESTART_DELAY = 1, 60


def _is_duration(value: Any) -> bool:
    """Return whether `value` is a positive number.

    Args:
        value: raw option.
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


# Options of the supervision, with the type and check of each of them.
_DAEMON = {
    "enabled": ("a boolean", lambda value: isinstance(value, bool)),
    "auto_restart": ("a boolean", lambda value: isinstance(value, bool)),
    "restart_delay": ("a number that is not negative", lambda value: value == 0 or _is_duration(value)),
    "max_restart_delay": ("a positive number", _is_duration),
    "heartbeat_interval": ("a positive number", _is_duration),
    "heartbeat_timeout": ("a positive number", _is_duration),
    "exit_timeout": ("a positive number", _is_duration),
}


class RunSchema:
    """Validator of the options of an application.

    - `path`: config file, `cordis.yml` by default;
    - `watch`: whether to follow the changes of that file, `False` by default;
    - `prelude`: declarations of the components loaded before that file;
    - `daemon`: supervision by a second process, see `supervise()`:
      `enabled`, `auto_restart`, `restart_delay`, `max_restart_delay`,
      `heartbeat_interval`, `heartbeat_timeout` and `exit_timeout`,
      where the durations are in seconds.
    """

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options with their defaults.
        options = {"path": "cordis.yml", "watch": False, "prelude": [], "daemon": {}}
        options.update((key, item) for key, item in (value or {}).items() if item is not None)
        # Problems found so far.
        issues: list[dict[str, Any]] = [
            {"message": f'unknown key "{key}"', "path": (key,)} for key in options if key not in ("path", "watch", "prelude", "daemon")
        ]
        if not isinstance(options["path"], str) or not options["path"]:
            issues.append({"message": "path must be a non-empty string", "path": ("path",)})
        if not isinstance(options["watch"], bool):
            issues.append({"message": "watch must be a boolean", "path": ("watch",)})
        # Declarations of the first components.
        prelude = options["prelude"]
        if not isinstance(prelude, list):
            issues.append({"message": "prelude must be an array", "path": ("prelude",)})
        else:
            for index, entry in enumerate(prelude):
                for issue in validate_spec_config(entry):
                    issues.append({"message": issue["message"], "path": ("prelude", index, *issue["path"])})
        # Options of the supervision.
        daemon = options["daemon"]
        if not isinstance(daemon, dict):
            issues.append({"message": "daemon must be a map", "path": ("daemon",)})
            return Result(issues=issues)
        daemon = options["daemon"] = {key: item for key, item in daemon.items() if item is not None}
        for key, item in daemon.items():
            if key not in _DAEMON:
                issues.append({"message": f'unknown key "{key}"', "path": ("daemon", key)})
            elif not _DAEMON[key][1](item):
                issues.append({"message": f"{key} must be {_DAEMON[key][0]}", "path": ("daemon", key)})
        if not issues:
            daemon.setdefault("restart_delay", DEFAULT_RESTART_DELAY)
            if daemon.setdefault("max_restart_delay", max(DEFAULT_MAX_RESTART_DELAY, daemon["restart_delay"])) < daemon["restart_delay"]:
                issues.append(
                    {"message": "max_restart_delay must not be less than restart_delay", "path": ("daemon", "max_restart_delay")}
                )
            daemon.setdefault("heartbeat_interval", DEFAULT_HEARTBEAT_INTERVAL)
            daemon.setdefault("exit_timeout", DEFAULT_EXIT_TIMEOUT)
            if daemon.get("heartbeat_timeout", float("inf")) <= daemon["heartbeat_interval"]:
                issues.append(
                    {"message": "heartbeat_timeout must exceed heartbeat_interval", "path": ("daemon", "heartbeat_timeout")}
                )
        return Result(issues=issues) if issues else Result(options)
