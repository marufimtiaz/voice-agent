from voice_agent.services.local.agreement import LocalAgreement


def test_first_hypothesis_is_all_tail():
    la = LocalAgreement()
    assert la.update("Hi, I'd like") == ("", "Hi, I'd like")


def test_words_two_runs_agree_on_become_settled():
    la = LocalAgreement()
    la.update("Hi, I'd like to")
    assert la.update("Hi I'd like to book an") == ("Hi I'd like to", "book an")


def test_comparison_ignores_case_and_punctuation():
    la = LocalAgreement()
    la.update("hi, i'd like")
    settled, _ = la.update("Hi. I'd like it")
    assert settled == "Hi. I'd like"  # shown in the newest spelling


def test_settled_is_never_withdrawn():
    la = LocalAgreement()
    la.update("with Dr. Smith next month")
    la.update("with Dr. Smith next month at")  # settled: with Dr. Smith next month
    settled, tail = la.update("with Dr. Smith next Monday at ten")
    assert settled == "with Dr. Smith next month"  # kept as shown, though "month" now disagrees
    assert tail == "at ten"  # the new words after the 5 settled ones


def test_empty_hypothesis_changes_nothing():
    la = LocalAgreement()
    la.update("Hello there")
    la.update("Hello there friend")
    assert la.update("") == ("Hello there", "")


def test_reset_starts_a_new_utterance():
    la = LocalAgreement()
    la.update("one two")
    la.update("one two three")
    la.reset()
    assert la.update("four") == ("", "four")
