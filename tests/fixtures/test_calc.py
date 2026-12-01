from calc import add, is_adult, clamp


def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0


def test_is_adult_boundary():
    assert is_adult(18) is True
    assert is_adult(17) is False
    assert is_adult(0)  is False


def test_clamp():
    assert clamp(5,  1, 10) == 5
    assert clamp(0,  1, 10) == 1
    assert clamp(11, 1, 10) == 10
