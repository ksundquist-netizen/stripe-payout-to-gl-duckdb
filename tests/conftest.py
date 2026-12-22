"""Session fixture for the committed sample, plus a closer for ad hoc runs."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from stripe_payout_gl.pipeline import PipelineResult, run_pipeline
from tests.helpers import ROOT


@pytest.fixture(scope="session")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Iterator[PipelineResult]:
    result = run_pipeline(
        input_dir=ROOT / "sample_data",
        output_dir=tmp_path_factory.mktemp("sample-output"),
        settings_path=ROOT / "config" / "settings.toml",
        coa_path=ROOT / "config" / "coa_mapping.csv",
        sql_dir=ROOT / "sql",
    )
    yield result
    result.connection.close()
