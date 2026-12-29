import pytest
from agents.tools import calculate, current_time, echo, word_count


def test_current_time_returns_utc_timestamp() -> None:
    value = current_time("现在几点")
    assert "T" in value
    assert value.endswith("+00:00")


def test_word_count_counts_words_or_chars() -> None:
    assert word_count("hello world") == "2 words"
    assert word_count("你好") == "2 chars"


def test_word_count_rejects_blank() -> None:
    with pytest.raises(ValueError, match="empty"):
        word_count("   ")


def test_calculate_evaluates_arithmetic() -> None:
    assert calculate("12 * 3") == "36"
    assert calculate("1 + 2 * 3") == "7"
    assert calculate("-4 + 1") == "-3"
    assert calculate("5 / 2") == "2.5"
    assert calculate("7 % 4") == "3"
    assert calculate("2 ** 3") == "8"


def test_calculate_rejects_invalid_expression() -> None:
    with pytest.raises(ValueError, match="invalid expression"):
        calculate("1 +")
    with pytest.raises(ValueError, match="unsupported"):
        calculate("abs(1)")
    with pytest.raises(ValueError, match="empty"):
        calculate("  ")


def test_echo_returns_stripped_text() -> None:
    assert echo("  随便说一句  ") == "随便说一句"


def test_echo_rejects_blank() -> None:
    with pytest.raises(ValueError, match="empty"):
        echo(" ")
