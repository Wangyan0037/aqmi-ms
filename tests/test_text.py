from aqmi.utils.text import split_fetch


def test_slash():
    text1 = "sss/as/as/sa"

    assert split_fetch(text1, '/', True) == 'sa'

    text2 = "123123"

    assert split_fetch(text2, '/', True) == text2
