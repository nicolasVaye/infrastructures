"""Top-level conftest: registers the NiceGUI user-simulation plugin for the
whole frontend test suite (pytest >= 8 requires ``pytest_plugins`` in a
top-level conftest, not in ``app/tests/conftest.py``)."""

# user_plugin provides the user-simulation fixtures without the full Selenium stack.
pytest_plugins = ['nicegui.testing.user_plugin']
