"""Tests for core.history.ConversationHistory."""

from core.history import ConversationHistory, Message


class TestMessage:
    def test_to_dict(self):
        m = Message(role="user", content="hello")
        d = m.to_dict()
        assert d["role"] == "user"
        assert d["content"] == "hello"
        assert "timestamp" in d

    def test_from_dict(self):
        d = {"role": "assistant", "content": "hi", "timestamp": "2025-01-01T00:00:00"}
        m = Message.from_dict(d)
        assert m.role == "assistant"
        assert m.content == "hi"


class TestConversationHistory:
    def test_empty_history(self):
        h = ConversationHistory()
        assert len(h) == 0
        assert bool(h) is False

    def test_add_user(self):
        h = ConversationHistory()
        h.add_user("hello")
        assert len(h) == 1
        assert h.get_all()[0].role == "user"
        assert h.get_all()[0].content == "hello"

    def test_add_assistant(self):
        h = ConversationHistory()
        h.add_assistant("world")
        assert len(h) == 1
        assert h.get_all()[0].role == "assistant"

    def test_get_recent(self):
        h = ConversationHistory(max_turns=50)
        for i in range(20):
            h.add_user(str(i))
        recent = h.get_recent(5)
        assert len(recent) == 5
        assert recent[-1].content == "19"

    def test_max_turns_bounded(self):
        h = ConversationHistory(max_turns=5)
        for i in range(10):
            h.add_user(str(i))
        assert len(h) == 5
        assert h.get_all()[0].content == "5"

    def test_clear(self):
        h = ConversationHistory()
        h.add_user("a")
        h.add_assistant("b")
        h.clear()
        assert len(h) == 0

    def test_get_log_lines(self):
        h = ConversationHistory()
        h.add_user("hello")
        h.add_assistant("world")
        lines = h.get_log_lines()
        assert "User: hello" in lines
        assert "Assistant: world" in lines

    def test_to_dict_list(self):
        h = ConversationHistory()
        h.add_user("hi")
        h.add_assistant("bye")
        data = h.to_dict_list()
        assert len(data) == 2
        assert data[0]["role"] == "user"

    def test_from_dict_list(self):
        data = [
            {"role": "user", "content": "a", "timestamp": "2025-01-01T00:00:00"},
            {"role": "assistant", "content": "b", "timestamp": "2025-01-01T00:00:01"},
        ]
        h = ConversationHistory.from_dict_list(data)
        assert len(h) == 2
        assert h.get_all()[1].content == "b"

    def test_observe_notified(self):
        h = ConversationHistory()
        received = []

        def cb(role, content):
            received.append((role, content))

        h.observe(cb)
        h.add_user("test")
        h.bus.drain()

        assert received == [("user", "test")]

    def test_bool_empty(self):
        assert bool(ConversationHistory()) is False

    def test_bool_nonempty(self):
        h = ConversationHistory()
        h.add_user("x")
        assert bool(h) is True
