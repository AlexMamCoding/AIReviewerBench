import pytest

from aireviewarena.domain.models import ModelRequest


@pytest.mark.parametrize(
    "messages",
    [
        (),
        (("user", "paper"),),
        (("system", "rules"), ("assistant", "old review")),
        (("system", "rules"), ("user", "paper"), ("assistant", "old review")),
        (("system", "rules"), ("user", "old paper"), ("user", "new paper")),
        (("user", "paper"), ("system", "rules")),
        (("system", ""), ("user", "paper")),
        (("system", "rules"), ("user", "   ")),
    ],
)
def test_request_cannot_carry_conversation_history(messages):
    with pytest.raises(ValueError, match="independent context"):
        ModelRequest("review", messages, "{}")


def test_independent_requests_do_not_share_a_mutable_message_container():
    first = ModelRequest("review", (("system", "rules"), ("user", "first paper")), "{}")
    second = ModelRequest("review", (("system", "rules"), ("user", "second paper")), "{}")
    assert first.messages[-1] == ("user", "first paper")
    assert second.messages[-1] == ("user", "second paper")
    assert first.messages is not second.messages
