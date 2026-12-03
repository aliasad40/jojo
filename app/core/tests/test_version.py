"""VERSION file is the single source of truth for the panel version."""

import pytest

from core.version import current_version


@pytest.mark.django_db
def test_current_version_reads_version_file():
    v = current_version()
    assert v and v != "0.0.0-unknown" and v[0].isdigit()
