import pytest

from tools.fake_phone import FakePhone


@pytest.fixture
def fake_phone():
    phone = FakePhone()
    phone.start()
    try:
        yield phone
    finally:
        phone.stop()
