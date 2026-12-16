from types import SimpleNamespace

from app.analysis.sentiment import ArticleAnalysis, analyze_article


class FakeMessages:
    def __init__(self, result, stop_reason="end_turn"):
        self.result, self.stop_reason, self.calls = result, stop_reason, []

    def parse(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=self.result)


def test_analyze_article_filters_unknown_symbols():
    msgs = FakeMessages(ArticleAnalysis(symbols=["nabil", "FAKE"], scope="company", sentiment=0.6, impact=0.7,
                                        summary="Q2 profit up 30%."))
    client = SimpleNamespace(messages=msgs)
    out = analyze_article("Nabil Q2 profit jumps", "body", ["NABIL", "ADBL"], client=client)
    assert out.symbols == ["NABIL"] and out.sentiment == 0.6
    call = msgs.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_format"] is ArticleAnalysis
    assert call["output_config"] == {"effort": "low"}
    assert "NABIL, ADBL" in call["messages"][0]["content"]


def test_refusal_returns_none():
    client = SimpleNamespace(messages=FakeMessages(None, stop_reason="refusal"))
    assert analyze_article("t", "b", ["A"], client=client) is None


def test_no_key_returns_none():
    assert analyze_article("t", "b", ["A"]) is None  # conftest clears ANTHROPIC_API_KEY
