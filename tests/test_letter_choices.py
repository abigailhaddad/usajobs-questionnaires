"""Guards the step that letters the page's choices before it is saved. Without it choices become question text."""
import pytest

from usajq.fetch import LETTER_JS
from usajq.parse_usastaffing import parse

sync_api = pytest.importorskip("playwright.sync_api")


def block(*labels):
    return '<div class="answertext">' + "".join(f'<div class="form-check"><input type="radio"><label>{x}</label></div>' for x in labels) + "</div>"


def test_choices_are_lettered_and_parsed():
    html = ("<div>Position Title</div><div>T</div><div>Agency</div><div>A</div><div>Announcement Number</div><div>1</div>"
            "<div>Open Period</div><div>x</div><div>Preferences</div><div>1.</div><div>Ready?<br>AFSC: 2T3</div>"
            + block("Yes", "No") + "<div>2.</div><div>Where?</div>" + block("A. Here", "K. There") + "<div>3.</div><div>Which?</div>"
            + block("A. One", "B. Two"))
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error:
            pytest.skip("no browser installed")
        page = browser.new_page()
        page.set_content(html)
        assert page.evaluate(LETTER_JS) == 6
        questions = parse(page.inner_text("body"))["questions"]
        browser.close()
    assert [[o["text"] for o in q["options"]] for q in questions] == [["Yes", "No"], ["Here", "There"], ["One", "Two"]]
    assert questions[0]["question_text"] == "Ready?\nAFSC: 2T3"
