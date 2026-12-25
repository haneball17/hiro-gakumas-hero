from hiro.vision import digits
from hiro.vision.tops import _recheck_truncated_lead

import pytest


@pytest.mark.parametrize(
    "first,reads,expected",
    [
        (8909, [58909, 58909], 58909),
        (130, [130848, 130848], 130848),
        (130, [130848, 130847], None),
        (130, [1300], None),
        (130, [98765], None),
        (130, [None], None),
    ],
)
def test_recheck_first_score(monkeypatch, first, reads, expected):
    values = iter(reads)
    monkeypatch.setattr(digits, "read_dddd", lambda img, box: next(values))
    assert _recheck_truncated_lead(None, first, 39976) == expected
