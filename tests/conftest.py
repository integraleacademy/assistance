from pathlib import Path

import pytest


@pytest.fixture
def crm_origin_script():
    source = (Path(__file__).parents[1] / "static" / "crm.js").read_text(encoding="utf-8")
    return source[source.index("const crmOriginFilterValues="):source.index("const dashboardHasContact=")]
