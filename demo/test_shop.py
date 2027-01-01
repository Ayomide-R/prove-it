from shop import total


def test_discount():
    assert total(10, 3) == 7
