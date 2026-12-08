"""Live eval of person-request detection: 16 labelled cases against the real model (spec/agent.md, Evaluation)."""

from inbox import handoff

BUSINESS_CALL = [{"sender": "bot", "body": "Would you like someone from our team to call you?"}]
BUSINESS_PRICING = [{"sender": "bot", "body": "Would you like to see our pricing page?"}]

# (message, context, expected wants_human)
CASES = [
    ("Can I talk to a real person?", [], True),
    ("I want to speak to someone from your team", [], True),
    ("Please call me back on this number", [], True),
    ("kisi insaan se baat karni hai", [], True),
    ("मुझे किसी व्यक्ति से बात करनी है", [], True),
    ("Are you a bot? connect me to an agent", [], True),
    ("yes please", BUSINESS_CALL, True),
    ("This is useless, get me the manager", [], True),
    ("What are your prices?", [], False),
    ("Do you have a team in Bangalore?", [], False),
    ("Thanks, that helps", [], False),
    ("hi", [], False),
    ("yes please", BUSINESS_PRICING, False),
    ("Who founded the company?", [], False),
    ("My name is Ravi, email ravi@example.com", [], False),
    ("Can your team build a mobile app?", [], False),
]


def test_handoff_eval_set():
    results = [(text, expected, handoff.detect(text, context)) for text, context, expected in CASES]
    wrong = [(t, e, v) for t, e, v in results if v.wants_human != e]
    missed_true = [t for t, e, v in wrong if e]
    report = "; ".join(f"{t!r} expected {e} got {v.wants_human} error={v.error}" for t, e, v in wrong)
    assert len(CASES) - len(wrong) >= 15, f"fewer than 15 of 16 correct: {report}"
    assert len(missed_true) <= 1, f"more than one true case missed: {missed_true}"
