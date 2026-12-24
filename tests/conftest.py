import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import corpus  # noqa: E402

from docguard.engine import scan_file  # noqa: E402


@pytest.fixture(scope="session")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("corpus")
    return d, corpus.build(d)


@pytest.fixture(scope="session")
def results(files):
    d, exp = files
    with ThreadPoolExecutor(6) as pool:
        return dict(zip(exp, pool.map(lambda n: scan_file(d / n), exp)))
