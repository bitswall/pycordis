"""Components of the example."""

from pycordis import Service


class Greeter(Service):
    """Provides `ctx.greeter`."""

    def __init__(self, ctx, config):
        """Read the prefix from the `config` of the entry, using the `ctx` of the component."""
        super().__init__(ctx, "greeter")
        # First word of the greeting.
        self.prefix = config["prefix"]

    def hello(self, name):
        """Return a greeting for `name`."""
        return f"{self.prefix}, {name}!"


def consumer(ctx, config):
    """Print the text of the `config`, and again on unload; `ctx` is not needed."""
    print(config["text"])
    return lambda: print("consumer unloaded")
