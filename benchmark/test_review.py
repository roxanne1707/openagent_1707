from internal.core.research.review import review


def test_critic_limits_and_revisions():
    calls = []
    def ask(role, schema, payload):
        calls.append(role)
        if role == "critic":
            return {"findings":[{"index":0,"reason":"Missing date","counter":[]}]} 
        return {"claims":[{"text":"Test","support":[]}]}
    draft, findings = review(ask, "Q", {})
    assert calls == ["analyst","critic","analyst","critic"]
    assert findings[0]["reason"] == "Missing date"

