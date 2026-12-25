"""The whole way of a plugin: the real command, the built-in marketplace, pip, and a running application."""

import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading

from fakes import add_plugin, packages

ENTRY = "# says hello\n- id: hello\n  # the component\n  name: pycordis_hello\n"
# A plugin that greets, and ends the application.
CODE = (
    "import asyncio, sys\n\n"
    "def default(ctx):\n"
    "    print('hello from the plugin', flush=True)\n"
    "    asyncio.get_running_loop().call_later(0.2, sys.exit)\n"
)


def test_install_run_and_remove(tmp_path):
    """A plugin is installed, runs with the application, and is removed again."""
    root = pathlib.Path(__file__).resolve().parents[2]
    index, project = tmp_path / "index", tmp_path / "project"
    index.mkdir()
    project.mkdir()
    python, site = packages.create_environment(tmp_path / "env")
    packages.add_wheel(index, "pycordis", "0.1.0")
    add_plugin(index, "pycordis-hello", files={"entry.yml": ENTRY, "__init__.py": CODE})

    class Handler(http.server.BaseHTTPRequestHandler):
        """Imitates PyPI."""

        def do_GET(self):  # noqa: N802 - the name is fixed by the library
            """Send the description of any package."""
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"releases": {"1.0": [{}]}}).encode())

        def log_message(self, *args):
            """Keep the output of the tests clean."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "plugins.yml").write_text("- package: pycordis-hello\n  author: Ann\n  description: {en: Says hello}\n")
    source = root / "packages" / "cli-cordis" / "src" / "pycordis_cli_cordis" / "cli.yml"
    config = source.read_text(encoding="utf-8")
    # the delivered file, with the packages of this test instead of PyPI
    official = {"url": str(tmp_path / "plugins.yml"), "index": f"http://127.0.0.1:{server.server_port}"}
    config = config.replace("    timeout: 600\n", f"    timeout: 600\n    python: {json.dumps(str(python))}\n")
    config = config.replace("name: pycordis_market_official\n", f"name: pycordis_market_official\n        config: {json.dumps(official)}\n")
    (tmp_path / "cli.yml").write_text(config, encoding="utf-8")
    env = {
        **os.environ, "PYCORDIS_CLI_CONFIG": str(tmp_path / "cli.yml"), "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(index),
        "PYTHONPATH": os.pathsep.join([*map(str, sorted(root.glob("packages/*/src"))), str(site)]), "PYTHONIOENCODING": "utf-8",
    }  # fmt: skip

    def execute(*args, answer=""):
        """Run the command in the project, and return its output."""
        result = subprocess.run(
            [sys.executable, "-m", "pycordis_cli_cordis", *args],
            cwd=project, env=env, input=answer, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout + result.stderr

    try:
        assert "Says hello" in execute("plugin", "search", "hello")
        output = execute("plugin", "install", "hello", answer="y\n")
        assert "pycordis-hello 1.0 by Ann" in output and "Added to cordis.yml: hello" in output
        assert (project / "cordis.yml").read_text(encoding="utf-8") == ENTRY
        assert "hello from the plugin" in execute("run")
        assert "pycordis-hello  1.0" in execute("plugin", "list")
        assert "Removed from cordis.yml: hello" in execute("plugin", "remove", "hello", "--yes")
        assert not (site / "pycordis_hello" / "__init__.py").exists()
        assert "pycordis-hello" not in (project / "requirements.txt").read_text()
    finally:
        server.shutdown()
        server.server_close()
