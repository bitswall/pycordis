"""The component that offers the tools of pycordis itself."""

from __future__ import annotations

import logging

from pycordis import Component, Context
from pycordis_i18n import Pack

from .application import offer_application_tools
from .plugins import offer_plugin_tools

# Texts of this package.
TEXTS = Pack(__file__)
# Receives the warning if the application has no logging service.
logger = logging.getLogger("pycordis.control")
# Tools that let an AI run any code, since a plugin can do anything.
POWERFUL = ("app_configure", "plugin_install", "plugin_update")


def _apply(ctx: Context) -> None:
    """Offer the tools, those for plugins only while the application has the service `std:market`.

    Args:
        ctx: context of the component.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)
    offer_application_tools(ctx, t)
    ctx.inject(["std:tools", "std:market"], lambda ctx: offer_plugin_tools(ctx, t))

    def warn(ctx: Context) -> None:
        """Warn about permissions that amount to full access.

        Args:
            ctx: context with the service that has the permissions.
        """
        # Options of that service.
        config = ctx["std:mcp"].config
        # Powerful tools that are allowed.
        names = [name for name in POWERFUL if name in config["allow"] and name not in config["deny"]]
        if names:
            # Logging service of the application, if there is one.
            service = ctx[Context.root].get("std:logger")
            (logger.warning if service is None else service("control").warn)("%s", t("powerful", names=", ".join(names)))

    ctx.inject(["std:mcp"], warn)


# The component.
Control = Component.define(_apply, name="control", inject=["std:tools"])
