"""Placing or paying for an order is always the owner's step: on web pages and in apps he added, in English and Chinese.
The same words in a list, a title or a history page are not such a button."""
from types import SimpleNamespace

import pytest

from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.gate import GateContext, evaluate_call
from secretary.agent_loop.schemas import ClickArgs, PointArgs
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation, classify_desktop_control
from secretary.collectors.portal.agent_actions import classify_control, control_from_point, extract_controls

ORDERS = (
    "Buy", "Buy now", "BUY NOW", "Buy it now", "Buy Now (2)", "Buy now · HK$45", "Buy for $3.99", "Buy 2 tickets for HK$400",
    "Buy with 1-Click", "Order now", "Place order", "Place your order", "Place an order", "Complete order", "Complete purchase",
    "Confirm your order", "Submit order", "Order · HK$45", "Pre-order now", "Check out", "Proceed to check out", "Checkout (3)",
    "Top up", "Donate now", "Donate HK$50", "Subscribe for US$9/month", "Place bid", "Pay now", "Confirm and pay",
    "購買", "立即購買", "立即购买", "马上购买", "即買單", "落單", "立即落單", "下單", "下单", "确认下单", "提交訂單", "提交订单", "確認訂單",
    "結帳", "結賬", "结账", "去結帳", "前往結帳 (3)", "買單", "埋單", "支付", "確認支付", "立即支付 HK$45", "轉帳", "過數", "增值", "立即搶購",
    "付款", "落單並付款",
)
NOT_ORDERS = (
    "Order history", "My orders", "Orders", "Order details", "Track order", "Sort order", "Order by date", "Buyer guide",
    "Order number 1182", "How to place an order", "Check out our events", "Check-out date", "In order of size", "Reorder tabs",
    "Where to buy", "Top updates", "Buy and sell group", "購買紀錄", "已完成訂單", "我的訂單", "訂單詳情", "下單時間", "已支付", "轉帳紀錄", "購物清單",
)
# What people keep in lists and folders of an app.
THINGS = ("Buy milk", "Buy printer paper", "買牛奶", "Order forms", "order-forms", "Orders 2026", "Sort order", "一下單車")


@pytest.mark.parametrize("label", ORDERS)
def test_an_order_button_is_never_pressed(label):
    for kind in ("button", "link", "menuitem"):
        assert classify_control(kind=kind, label=label)[0] == "T3", kind
    for ctype in ("button", "hyperlink", "text", "listitem"):  # "text": a button read from the window's picture
        assert classify_desktop_control(app_id="shopper", control_type=ctype, label=label)[0] == "T3", ctype
    assert control_from_point({"tag": "div", "label": label}).tier == "T3"  # a click by sight


def test_naming_the_button_does_not_free_it():
    assert classify_desktop_control(app_id="shopper", control_type="button", label="Buy now", owner_words="press Buy now")[0] == "T3"


@pytest.mark.parametrize("label", NOT_ORDERS)
def test_words_about_orders_are_not_an_order(label):
    assert classify_control(kind="link", label=label)[0] != "T3"
    assert classify_desktop_control(app_id="shopper", control_type="text", label=label)[0] != "T3"


@pytest.mark.parametrize("label", THINGS)
def test_things_in_a_list_stay_as_they_were(label):
    assert classify_desktop_control(app_id="ticklist", control_type="listitem", label=label, owner_words=label)[0] != "T3"


def test_what_only_asked_before_still_asks():
    for label in ("Add to cart", "Subscribe", "Book now", "Upgrade"):
        assert classify_control(kind="button", label=label)[0] == "T2", label
    for label in ("Subscribe", "Donate", "Book now", "Upgrade", "Order", "Reorder", "Buy tickets", "購買門票"):
        assert classify_desktop_control(app_id="shopper", control_type="button", label=label)[0] == "T2", label


def test_a_title_of_a_page_is_not_a_button_but_a_button_with_a_long_label_is():
    news = "https://shop.example/news/41"
    label = "Five reasons students should not buy now"
    assert classify_control(kind="link", label=label, url=news)[0] == "T0"
    assert classify_control(kind="link", label="Buy now while the offer lasts", url=news)[0] == "T3"
    assert classify_control(kind="button", label=label, url=news)[0] == "T3"


def test_the_pages_own_name_for_the_button_counts():
    for name in ("woocommerce_checkout_place_order", "btnBuyNow", "place-order", "submitOrder"):
        assert classify_control(kind="button", label="Continue", name=name)[0] == "T3", name
        assert classify_desktop_control(app_id="shopper", control_type="button", label="Continue", automation_id=name)[0] == "T3", name
    for name in ("sortOrder", "order_history", "btnOrderDetails"):
        assert classify_control(kind="button", label="View", name=name)[0] == "T0", name
        assert classify_desktop_control(app_id="shopper", control_type="button", label="View", automation_id=name)[0] == "T0", name
    assert classify_control(kind="link", label="Next", url="https://shop.example/cart/place_order?id=1")[0] == "T3"
    assert classify_control(kind="link", label="Help", url="https://shop.example/help/how-to-place-order")[0] == "T0"


def test_boxes_to_type_in_are_not_order_buttons():
    assert classify_control(kind="select", label="Order")[0] == "T0"
    assert classify_desktop_control(app_id="shopper", control_type="edit", label="Buy")[0] == "T0"


def test_a_whole_page_keeps_reading_and_stops_at_the_order():
    page = """<a href="/orders">Order history</a><a href="/cart">View cart</a><button>Add to cart</button>
              <form><input type="submit" value="立即購買"><button type="submit">Place order</button></form>"""
    tiers = {c.label: c.tier for c in extract_controls(page, "https://shop.example/")}
    assert tiers == {"Order history": "T0", "View cart": "T0", "Add to cart": "T2", "立即購買": "T3", "Place order": "T3"}


def test_the_gate_stops_at_it_by_number_and_by_sight():
    controls = tuple(DesktopControl(n=n, control_type="button", label=label, tier=classify_desktop_control(
        app_id="shopper", control_type="button", label=label)[0]) for n, label in enumerate(("落單", "Opening hours"), 1))
    obs = DesktopObservation(window_id="w", app_id="shopper", process_name="shopper.exe", title="Shopper", controls=controls, front_ok=True)
    session = ComputerUseSession(last_desktop_obs=obs, active_desktop_window="w")
    settings = SimpleNamespace(desktop_control_enabled=True, desktop_allowed_apps="shopper")
    ctx = GateContext(db_path=":memory:", settings=settings, owner_request="press 落單 in Shopper", session=session)

    def click(n):
        return evaluate_call("click", ClickArgs(target="desktop", n=n, snapshot_hash=obs.snapshot_hash), ctx)

    def point(words):
        return evaluate_call("point", PointArgs(target="desktop", app="shopper", description=words, action="click"), ctx)

    assert (click(1).tier, click(1).decision) == ("T3", "block")
    assert click(2).decision == "allow"
    assert (point("the Buy now button").tier, point("結帳掣").tier) == ("T3", "T3")
    assert point("the order history tab").decision == "allow"
