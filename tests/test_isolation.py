"""Tests that the suite cannot reach the real keychain or browser."""

import subprocess
import sys
import webbrowser

import keyring
import pytest
from keyring.backends import fail


def test_keyring_has_no_store():
    command = "import keyring; print(type(keyring.get_keyring()).__module__)"
    child = subprocess.run([sys.executable, "-c", command], capture_output=True, text=True, check=True)
    assert child.stdout.strip() == "keyring.backends.fail"
    assert isinstance(keyring.get_keyring(), fail.Keyring)


@pytest.mark.parametrize("name", ["get", "open"])
def test_a_browser_fails_the_test(name):
    with pytest.raises(pytest.fail.Exception, match="opened a real browser"):
        getattr(webbrowser, name)("https://example.org")
