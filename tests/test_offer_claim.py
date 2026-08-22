from services.offer_claim import find_cta_candidates, is_checkout_url


def test_checkout_url_matching():
    assert is_checkout_url("https://payments.google.com/xxx") is True
    assert is_checkout_url("https://one.google.com/checkout?offer=1") is True
    assert is_checkout_url("https://store.google.com/subscriptions/checkout") is True
    assert is_checkout_url("https://example.com/nothing") is False


def test_offers_page_itself_is_not_checkout():
    # regression: /offers TIDAK boleh dianggap URL checkout
    import config
    assert is_checkout_url(config.OFFERS_URL) is False


def test_find_cta_candidates_by_keyword():
    class El:
        def __init__(self, text):
            self.text = text

    buttons = [El("Learn more"), El("Claim 12-month free trial of Gemini Pro"), El("Sign in")]
    cta = find_cta_candidates(buttons)
    assert len(cta) == 1 and "gemini" in cta[0].text.lower()


def test_find_cta_empty_text_skipped():
    class El:
        def __init__(self, text):
            self.text = text

    assert find_cta_candidates([El(""), El(None), El("redeem offer")]).pop().text == "redeem offer"


def test_find_cta_survives_broken_elements():
    class Broken:
        text = property(lambda self: (_ for _ in ()).throw(RuntimeError("stale")))

    assert find_cta_candidates([Broken()]) == []
