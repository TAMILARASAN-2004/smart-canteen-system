from datetime import time

from app import (
    get_food_image_url,
    get_food_add_window_error,
    get_meal_type_from_collection_time,
    get_order_cutoff,
    format_payment_display,
    format_money,
)


def test_payment_page_describes_manual_upi_verification_only():
    from app import app

    client = app.test_client()
    with client.session_transaction() as session:
        session["student_id"] = 1
        session["pending_order"] = {
            "food_name": "Meals",
            "order_number": "ORD-001",
            "quantity": 1,
            "total_amount": 75.0,
            "food_id": 1,
        }

    response = client.get("/payment")
    assert response.status_code == 200
    html = response.get_data(as_text=True).lower()
    assert "upi payment request qr" in html
    assert "manual verification" in html
    assert "does not automatically verify" in html or "automatic verification" in html


def test_payment_page_uses_static_qr_image_without_amount():
    from app import app

    client = app.test_client()
    with client.session_transaction() as session:
        session["student_id"] = 1
        session["pending_order"] = {
            "food_name": "Meals",
            "order_number": "ORD-001",
            "quantity": 1,
            "total_amount": 80.0,
            "food_id": 1,
        }

    response = client.get("/payment")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "/static/images/payment_qr.jpeg" in html
    assert "/payment-qr/ORD-001" not in html
    assert "amount=" not in html.lower()


def test_lunch_meal_type_is_reported():
    assert get_meal_type_from_collection_time(time(12, 0)) == "Lunch"


def test_fixed_food_uses_a_matching_image():
    assert get_food_image_url("Veg Rice") == "/static/images/regular_rice.svg"


def test_special_food_uses_its_name_for_image_search():
    assert "special%20food%2Cfood" in get_food_image_url("Special Food")


def test_dinner_meal_type_is_reported():
    assert get_meal_type_from_collection_time(time(21, 0)) == "Dinner"


def test_lunch_food_can_be_added_only_from_8_to_9_am():
    assert get_food_add_window_error(time(12, 0), time(7, 59))
    assert get_food_add_window_error(time(12, 0), time(8, 0)) is None
    assert get_food_add_window_error(time(12, 0), time(8, 59)) is None
    assert get_food_add_window_error(time(12, 0), time(9, 0))


def test_dinner_food_can_be_added_only_from_2_to_4_pm():
    assert get_food_add_window_error(time(21, 0), time(13, 59))
    assert get_food_add_window_error(time(21, 0), time(14, 0)) is None
    assert get_food_add_window_error(time(21, 0), time(15, 59)) is None
    assert get_food_add_window_error(time(21, 0), time(16, 0))


def test_student_order_cutoffs_are_listed_for_lunch_and_dinner():
    assert get_order_cutoff(time(12, 0)) == (time(11, 0), "Lunch orders close at 11:00 AM.")
    assert get_order_cutoff(time(21, 0)) == (time(19, 0), "Dinner orders close at 7:00 PM.")


def test_unknown_collection_time_defaults_to_meal():
    assert get_meal_type_from_collection_time(time(14, 30)) == "Meal"


def test_cash_on_collection_is_not_rendered_twice():
    assert format_payment_display("Cash on Collection", "Cash on Collection", "") == "Cash on Collection"


def test_online_payment_keeps_method_and_status_distinct():
    assert format_payment_display("Online Payment", "Pending Verification", "TXN-123") == "Online Payment<br>Pending Verification<br>TXN-123"


def test_online_payment_includes_paid_amount_for_admin_display():
    assert format_payment_display("Online Payment", "Pending Verification", "TXN-123", 75.0) == "Online Payment<br>Pending Verification<br>TXN-123<br>Amount Paid: ₹75.00"


def test_format_money_formats_indian_rupees_consistently():
    assert format_money(149) == "₹149.00"
    assert format_money("75.5") == "₹75.50"
    assert format_money(None) == "₹0.00"
