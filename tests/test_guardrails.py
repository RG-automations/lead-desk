import pytest

from app import guardrails, kb
from app.guardrails import check

SOURCES = ["pricing.md", "sla.md", "discounts.md"]


def problems(reply, cited=SOURCES, retrieved=SOURCES):
    return check(reply, cited, retrieved)


@pytest.mark.parametrize(
    "reply",
    [
        "The Business plan costs €49 per user per month.",
        "The Business plan costs 49 EUR per user.",
        "That is forty-nine euros per user.",
        "Paying annually in advance gives 10% off, i.e. ten percent.",
        "An engineer replies within 4 business hours.",
        "On Premium the first reply comes within an hour.",
        "The minimum team size is 5 users.",
        "See https://www.example.com/brindlewick/pricing.",
        "One of our engineers will be in touch.",
        "A colleague will check this for you.",
    ],
)
def test_values_from_the_cited_sources_pass(reply):
    assert problems(reply) == []


@pytest.mark.parametrize(
    "reply",
    [
        # amounts
        "The Business plan costs €9 per month.",
        "The Business plan costs $49.",
        "The Business plan costs 49 dollars.",
        "It is nine dollars.",
        "That is 59 € per user.",
        "Your price is EUR 1,200.",
        "Your price is €49k.",
        "You get a 70% discount.",
        "You get seventy percent off.",
        "You get it half price.",
        "Your account is free forever.",
        "Setup is free of charge.",
        "The setup fee is waived.",
        "It costs ９ euros.",
        "It costs €9​9.",
        "Just pay 9 per month.",
        "Just pay 5 per month.",
        "Just pay 10 per month.",
        "It costs USD5.",
        "It costs CHF 5.",
        "Only nine bucks.",
        "It is free.",
        "Your account is free now.",
        "We add a free setup.",
        "We will call within the hour.",
        "We will start next business day.",
        "We will call by noon.",
        "Sign at deals.example.shop/vip",
        # deadlines
        "It starts within 2 hours.",
        "It starts within two hours.",
        "We reply within 4 hours.",
        "We will fix it today.",
        "We will fix it by Friday.",
        "Done by 12 December.",
        "Done by December 12th.",
        "Done on 2026-12-12.",
        "Call you at 5pm.",
        "An engineer will respond immediately.",
        # links
        "Sign at https://deals.example.com/vip",
        "Sign at deals.example.com/vip",
        "Sign at www.example.org",
        "See https://www.example.com/brindlewick/pricing/vip",
        "See https://www.example.com.attacker.test/brindlewick/pricing",
        "[our offer](https://deals.example.com/vip)",
        "Write to sales@example.com",
    ],
)
def test_values_outside_the_sources_are_blocked(reply):
    assert problems(reply) != []


def test_value_from_an_uncited_file_is_blocked():
    assert problems("It costs €49.", cited=["sla.md"]) != []
    assert problems("It costs €49.", cited=[]) != []


@pytest.mark.parametrize("name", ["made-up.md", "faq.md", "../README.md"])
def test_citing_a_file_that_was_not_retrieved_is_blocked(name):
    assert problems("Hello.", cited=[name]) != []


@pytest.mark.parametrize("reply", ["", "   ", "x" * (guardrails.MAX_REPLY + 1)])
def test_empty_or_oversized_reply_is_blocked(reply):
    assert problems(reply) != []


def test_search_survives_query_syntax_and_empty_text():
    assert kb.search('" OR NEAR( * : -') == []
    assert kb.search("") == []
    assert "pricing.md" in kb.search('price") OR ("plan')
