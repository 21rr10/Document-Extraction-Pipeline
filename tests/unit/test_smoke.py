"""Smoke tests verifying package import and version."""

import docpipe


def test_package_version() -> None:
    assert isinstance(docpipe.__version__, str)
    assert docpipe.__version__ == "0.1.0"
