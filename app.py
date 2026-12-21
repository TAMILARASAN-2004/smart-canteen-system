from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from database import get_db_connection
from datetime import datetime, timedelta, time
from io import BytesIO
from urllib.parse import quote
import random
import os

try:
    import qrcode
except ImportError:  # pragma: no cover - installed in project requirements at runtime.
    qrcode = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("HTTPS", "0") == "1"
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

REGULAR_MENU = {
    "Monday": ["Sambar", "Veg Rice", "Chicken Rice", "Meals", "Parotta"],
    "Tuesday": ["Veg Rice", "Curd Rice", "Chapathi", "Veg Biryani"],
    "Wednesday": ["Biryani", "Chicken Rice", "Sambar"],
    "Thursday": ["Meals", "Veg Biryani", "Curd Rice"],
    "Friday": ["Tomato Rice", "Lemon Rice", "Curd Rice"],
    "Saturday": ["Sambar", "Curd Rice", "Meals"],
}

NON_VEGETARIAN_REGULAR_FOOD = {"Chicken Rice", "Biryani"}


def ensure_payment_schema():
    """Add payment fields when upgrading an existing canteen database."""
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'orders'
              AND COLUMN_NAME = 'payment_status'
        """)
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE orders
                ADD COLUMN payment_method VARCHAR(30) NOT NULL DEFAULT 'Cash on Collection',
                ADD COLUMN payment_reference VARCHAR(100) NULL,
                ADD COLUMN payment_status VARCHAR(30) NOT NULL DEFAULT 'Cash on Collection',
                ADD COLUMN paid_at TIMESTAMP NULL
            """)
            connection.commit()
        else:
            for column_name, definition in (
                ("payment_method", "VARCHAR(30) NOT NULL DEFAULT 'Cash on Collection'"),
                ("payment_reference", "VARCHAR(100) NULL"),
            ):
                cursor.execute("""
                    SELECT COUNT(*)
                    FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE()
                      AND TABLE_NAME = 'orders'
                      AND COLUMN_NAME = %s
                """, (column_name,))
                if cursor.fetchone()[0] == 0:
                    cursor.execute(
                        f"ALTER TABLE orders ADD COLUMN {column_name} {definition}"
                    )
            connection.commit()
    finally:
        cursor.close()
        connection.close()


def normalize_upi_amount(amount):
    """Return a UPI-safe decimal string from a money value."""
    try:
        amount_value = float(amount)
    except (TypeError, ValueError):
        return "0"
    if amount_value.is_integer():
        return str(int(amount_value))
    return f"{amount_value:.2f}"


def format_money(value):
    """Return a consistent INR display string for menu and order amounts."""
    try:
        amount_value = float(value)
    except (TypeError, ValueError):
        return "₹0.00"
    return f"₹{amount_value:.2f}"


def get_food_image_url(food_name):
    """Return a local food image for regular dishes and a search image for specials."""
    normalized_name = " ".join(str(food_name or "").lower().split())
    regular_image_files = {
        "sambar": "regular_sambar.svg",
        "veg rice": "regular_rice.svg",
        "chicken rice": "regular_chicken_rice.svg",
        "meals": "regular_thali.svg",
        "parotta": "regular_bread.svg",
        "curd rice": "regular_rice.svg",
        "chapathi": "regular_bread.svg",
        "veg biryani": "regular_biryani.svg",
        "biryani": "regular_biryani.svg",
        "tomato rice": "regular_rice.svg",
        "lemon rice": "regular_rice.svg",
    }
    if normalized_name in regular_image_files:
        return f"/static/images/{regular_image_files[normalized_name]}"
    image_tags = quote(f"{normalized_name},food", safe="")
    return f"https://loremflickr.com/900/600/{image_tags}"


def get_meal_type_from_collection_time(collection_time):
    """Return a friendly meal name based on the menu collection time."""
    if isinstance(collection_time, timedelta):
        collection_time = (datetime.min + collection_time).time()
    elif isinstance(collection_time, datetime):
        collection_time = collection_time.time()
    elif isinstance(collection_time, str):
        for pattern in ("%H:%M:%S", "%H:%M"):
            try:
                collection_time = datetime.strptime(collection_time, pattern).time()
                break
            except ValueError:
                continue
        else:
            return "Meal"

    if not isinstance(collection_time, time):
        return "Meal"

    if collection_time == time(12, 0):
        return "Lunch"
    if collection_time == time(21, 0):
        return "Dinner"
    return "Meal"


def get_food_add_window_error(collection_time, current_time=None):
    """Return an error when food is added outside its meal's admin window."""
    if current_time is None:
        current_time = datetime.now().time()

    meal_windows = {
        time(12, 0): (time(8, 0), time(9, 0), "Lunch", "8:00 AM and 9:00 AM"),
        time(21, 0): (time(14, 0), time(16, 0), "Dinner", "2:00 PM and 4:00 PM"),
    }
    window = meal_windows.get(collection_time)
    if window is None:
        return "Collection time must be 12:00 PM or 9:00 PM."

    start_time, end_time, meal_name, display_window = window
    if not start_time <= current_time < end_time:
        return f"Special {meal_name.lower()} food can be added only between {display_window}."
    return None


def get_order_cutoff(collection_time):
    """Return the student order cutoff and its display message for a meal."""
    if collection_time == time(12, 0):
        return time(11, 0), "Lunch orders close at 11:00 AM."
    if collection_time == time(21, 0):
        return time(19, 0), "Dinner orders close at 7:00 PM."
    return None, "This food has an invalid collection schedule."


def build_upi_payment_url(order_number, amount, upi_id="collegecanteen@upi"):
    """Build a UPI payment URL that includes the amount for the current order."""
    amount_value = normalize_upi_amount(amount)
    return (
        f"upi://pay?pa={upi_id}&pn={quote('College Canteen')}&am={amount_value}"
        f"&cu=INR&tn={quote(f'Order {order_number}') }"
    )


def ensure_student_schema():
    """Add student contact fields when upgrading an existing database."""
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        for column_name, definition in (
            ("name", "VARCHAR(150) NULL"),
            ("department", "VARCHAR(100) NULL"),
            ("phone", "VARCHAR(30) NULL"),
            ("address", "VARCHAR(255) NULL"),
        ):
            cursor.execute("""
                SELECT COUNT(*)
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'students'
                  AND COLUMN_NAME = %s
            """, (column_name,))
            if cursor.fetchone()[0] == 0:
                cursor.execute(f"ALTER TABLE students ADD COLUMN {column_name} {definition}")
        connection.commit()
    finally:
        cursor.close()
        connection.close()


def ensure_food_schema():
    """Add menu type when upgrading an existing canteen database."""
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'food_menu'
              AND COLUMN_NAME = 'menu_type'
        """)
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE food_menu
                ADD COLUMN menu_type VARCHAR(20) NOT NULL DEFAULT 'Regular'
            """)
            connection.commit()
        cursor.execute("""
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = 'food_menu'
              AND COLUMN_NAME = 'image_path'
        """)
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE food_menu
                ADD COLUMN image_path VARCHAR(255) NULL
            """)
            connection.commit()
    finally:
        cursor.close()
        connection.close()


def ensure_regular_menu(start_date=None):
    """Create the fixed Monday-to-Saturday regular menu without duplicates."""
    ensure_food_schema()
    start_date = start_date or datetime.now().date()
    monday = start_date - timedelta(days=start_date.weekday())
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        for day_offset in range(6):
            menu_date = monday + timedelta(days=day_offset)
            day_name = menu_date.strftime("%A")
            for food_name in REGULAR_MENU[day_name]:
                price = 150 if food_name in NON_VEGETARIAN_REGULAR_FOOD else 120
                for collection_time in ("12:00:00", "21:00:00"):
                    cursor.execute("""
                        SELECT id FROM food_menu
                        WHERE food_name = %s AND food_date = %s
                          AND collection_time = %s AND menu_type = 'Regular'
                    """, (food_name, menu_date, collection_time))
                    if cursor.fetchone() is None:
                        cursor.execute("""
                            INSERT INTO food_menu
                            (food_name, price, food_date, available_quantity, collection_time, menu_type)
                            VALUES (%s, %s, %s, %s, %s, 'Regular')
                        """, (food_name, price, menu_date, 999999, collection_time))
        connection.commit()
    finally:
        cursor.close()
        connection.close()

@app.route("/health")
def health():
    return "ok"

# -------------------- HOME --------------------

@app.route("/")
def index():
    return render_template("index.html")

# -------------------- STUDENT SIGNUP --------------------

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        phone = request.form["phone"].strip()
        address = request.form["address"].strip()

        if not phone or not address:
            return render_template("signup.html",
                                   error="Phone number and address are required.")

        ensure_student_schema()

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT * FROM students WHERE email = %s", (email,))
        student = cursor.fetchone()
        if student is not None and student["password"] is not None:
            cursor.close()
            connection.close()
            return render_template("signup.html",
                                   error="Account already exists. Please login.")

        if student is None:
            cursor.execute("INSERT IGNORE INTO students (email) VALUES (%s)", (email,))
            connection.commit()

        cursor.close()
        connection.close()

        session["signup_email"] = email
        session["signup_phone"] = phone
        session["signup_address"] = address
        return redirect(url_for("create_password"))

    return render_template("signup.html")

# -------------------- CREATE PASSWORD --------------------

@app.route("/create-password", methods=["GET", "POST"])
def create_password():
    if "signup_email" not in session:
        return redirect(url_for("signup"))

    if request.method == "POST":
        password = request.form["password"]
        confirm_password = request.form["confirm_password"]

        if password != confirm_password:
            return render_template("create_password.html",
                                   error="Passwords do not match.")

        if len(password) < 6:
            return render_template("create_password.html",
                                   error="Password must contain at least 6 characters.")

        email = session["signup_email"]
        phone = session["signup_phone"]
        address = session["signup_address"]
        hashed_password = generate_password_hash(password)

        connection = get_db_connection()
        cursor = connection.cursor()
        cursor.execute("""
            UPDATE students
            SET password = %s, phone = %s, address = %s
            WHERE email = %s
        """, (hashed_password, phone, address, email))
        connection.commit()
        cursor.close()
        connection.close()

        session.pop("signup_email", None)
        session.pop("signup_phone", None)
        session.pop("signup_address", None)
        return redirect(url_for("login"))

    return render_template("create_password.html")

# -------------------- STUDENT LOGIN --------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT * FROM students WHERE email = %s", (email,))
        student = cursor.fetchone()
        cursor.close()
        connection.close()

        if student is None:
            return render_template("login.html", error="Student email not found.")

        if student["password"] is None:
            return render_template("login.html",
                                   error="Please complete signup first.")

        if not check_password_hash(student["password"], password):
            return render_template("login.html", error="Incorrect password.")

        session["student_id"] = student["id"]
        session["student_email"] = student["email"]
        return redirect(url_for("student_dashboard"))

    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))

@app.route("/student-dashboard")
def student_dashboard():
    if "student_id" not in session:
        return redirect(url_for("login"))
    return render_template("student_dashboard.html",
                           email=session["student_email"])

# -------------------- ADMIN LOGIN --------------------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT * FROM admins WHERE email = %s", (email,))
        admin = cursor.fetchone()

        if admin is None:
            cursor.close()
            connection.close()
            return render_template("admin/login.html",
                                   error="Invalid admin email.")

        stored_password = admin["password"]
        valid = False

        # Initial SQL seed uses plain text; after successful first login,
        # replace it with a secure hash.
        try:
            valid = check_password_hash(stored_password, password)
        except (ValueError, TypeError):
            valid = False

        if not valid and stored_password == password:
            hashed = generate_password_hash(password)
            cursor.execute("UPDATE admins SET password = %s WHERE id = %s",
                           (hashed, admin["id"]))
            connection.commit()
            valid = True

        cursor.close()
        connection.close()

        if not valid:
            return render_template("admin/login.html",
                                   error="Incorrect password.")

        session["admin_id"] = admin["id"]
        session["admin_email"] = admin["email"]
        return redirect(url_for("admin_dashboard"))

    return render_template("admin/login.html")

@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))

@app.route("/admin/dashboard")
def admin_dashboard():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    remove_old_orders()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("SELECT COUNT(*) AS total FROM students")
    student_count = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM orders WHERE order_date = CURDATE()")
    order_count = cursor.fetchone()["total"]

    cursor.close()
    connection.close()

    return render_template("admin/dashboard.html",
                           student_count=student_count,
                           order_count=order_count)

# -------------------- ADMIN STUDENTS --------------------

@app.route("/admin/add-student", methods=["GET", "POST"])
def add_student():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    if request.method == "POST":
        email = request.form["email"].strip().lower()
        connection = get_db_connection()
        cursor = connection.cursor()

        try:
            cursor.execute("INSERT INTO students (email) VALUES (%s)", (email,))
            connection.commit()
            flash("Student email added successfully.")
        except Exception:
            connection.rollback()
            flash("Email already exists.")

        cursor.close()
        connection.close()
        return redirect(url_for("students"))

    return render_template("admin/add_student.html")

@app.route("/admin/students")
def students():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_student_schema()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
        SELECT id, email, name, department, phone, address, password
        FROM students
        ORDER BY id ASC
    """)
    student_list = cursor.fetchall()
    cursor.close()
    connection.close()

    return render_template("admin/students.html", students=student_list)

# -------------------- ADMIN FOOD MENU --------------------

def remove_expired_food():
    """Remove past menu rows that are not needed by the order history."""
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("""
            DELETE FROM food_menu
            WHERE food_date < %s
                  AND (menu_type IS NULL OR menu_type <> 'Regular')
                  AND NOT EXISTS (
                  SELECT 1 FROM orders WHERE orders.food_id = food_menu.id
              )
        """, (datetime.now().date(),))
        connection.commit()
    finally:
        cursor.close()
        connection.close()

def remove_old_orders():
    """Delete order history older than the ten-day retention window."""
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("""
            DELETE ot
            FROM order_otp ot
            JOIN orders o ON ot.order_id = o.id
            WHERE o.created_at < NOW() - INTERVAL 10 DAY
        """)
        cursor.execute("""
            DELETE FROM orders
            WHERE created_at < NOW() - INTERVAL 10 DAY
        """)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()

def format_collection_time(value):
    """Display MySQL TIME values in a 12-hour format."""
    if isinstance(value, timedelta):
        value = (datetime.min + value).time()
    if isinstance(value, time):
        return value.strftime("%I:%M %p").lstrip("0")
    if value:
        for pattern in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(str(value), pattern).strftime("%I:%M %p").lstrip("0")
            except ValueError:
                continue
        return str(value)
    return ""

def format_order_timestamp(value):
    """Return order placement date, weekday, and time for admin history."""
    if isinstance(value, datetime):
        return {
            "date": value.strftime("%d %b %Y"),
            "day": value.strftime("%A"),
            "time": value.strftime("%I:%M %p").lstrip("0")
        }
    return {"date": str(value or ""), "day": "", "time": ""}


def format_payment_display(payment_method, payment_status, payment_reference=None, amount_paid=None):
    """Avoid duplicating identical payment labels in admin tables."""
    parts = []
    method = (payment_method or "").strip()
    status = (payment_status or "").strip()
    reference = (payment_reference or "").strip()

    if method and status and method == status:
        parts.append(method)
    else:
        if method:
            parts.append(method)
        if status:
            parts.append(status)
    if reference:
        parts.append(reference)

    if amount_paid is not None:
        try:
            amount_value = float(amount_paid)
        except (TypeError, ValueError):
            amount_value = None

        if amount_value is not None:
            parts.append(f"Amount Paid: ₹{amount_value:.2f}")
        else:
            parts.append(f"Amount Paid: ₹{amount_paid}")

    return "<br>".join(parts)


@app.route("/admin/add-food", methods=["GET", "POST"])
def add_food():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_food_schema()

    if request.method == "POST":
        food_name = request.form.get("food_name", "").strip()
        price_text = request.form.get("price", "").strip()
        food_date = request.form.get("food_date", "").strip()
        collection_time = request.form.get("collection_time", "").strip()
        menu_type = "Special"
        image_file = request.files.get("food_image")

        # Validate the form before sending data to MySQL.
        if not food_name or not price_text or not food_date or not collection_time:
            return render_template(
                "admin/add_food.html",
                error="Please fill in all fields.",
                today=datetime.now().date()
            )

        try:
            price = float(price_text)
            selected_date = datetime.strptime(food_date, "%Y-%m-%d").date()
            parsed_collection_time = datetime.strptime(collection_time.upper(), "%I:%M %p")

            if price < 0:
                raise ValueError("Price cannot be negative.")
            if selected_date < datetime.now().date():
                raise ValueError("Food date cannot be in the past.")
            if selected_date.weekday() > 5:
                raise ValueError("Menu can only be added from Monday to Saturday.")
            if parsed_collection_time.time() not in (time(12, 0), time(21, 0)):
                raise ValueError("Collection time must be 12:00 PM or 9:00 PM.")
            add_window_error = get_food_add_window_error(
                parsed_collection_time.time(), datetime.now().time()
            )
            if add_window_error:
                raise ValueError(add_window_error)

            image_path = None
            if image_file and image_file.filename:
                safe_name = secure_filename(image_file.filename)
                extension = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
                if not safe_name or extension not in ALLOWED_IMAGE_EXTENSIONS:
                    raise ValueError("Food image must be JPG, JPEG, PNG, or WEBP.")
                image_name = f"food_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{random.randint(1000, 9999)}.{extension}"
                image_directory = os.path.join(app.static_folder, "images")
                os.makedirs(image_directory, exist_ok=True)
                image_file.save(os.path.join(image_directory, image_name))
                image_path = f"images/{image_name}"

            connection = get_db_connection()
            cursor = connection.cursor()
            cursor.execute("""
                INSERT INTO food_menu
                 (food_name, price, food_date, available_quantity, collection_time, menu_type, image_path)
                 VALUES (%s, %s, %s, %s, %s, %s, %s)
                 """, (food_name, price, food_date, 999999,
                     parsed_collection_time.strftime("%H:%M:%S"), menu_type, image_path))
            connection.commit()
            cursor.close()
            connection.close()

            flash("Food added successfully.")
            return redirect(url_for("admin_menu"))

        except ValueError as exc:
            return render_template(
                "admin/add_food.html",
                error=str(exc),
                today=datetime.now().date()
            )
        except Exception as exc:
            if "connection" in locals():
                try:
                    connection.rollback()
                    cursor.close()
                    connection.close()
                except Exception:
                    pass
            return render_template(
                "admin/add_food.html",
                error=f"Database error: {exc}",
                today=datetime.now().date()
            )

    return render_template("admin/add_food.html", today=datetime.now().date())

@app.route("/admin/menu")
def admin_menu():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_food_schema()
    ensure_regular_menu()
    remove_expired_food()
    today = datetime.now().date()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=5)
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
        SELECT * FROM food_menu
        WHERE food_date BETWEEN %s AND %s
        ORDER BY food_date, collection_time
    """, (week_start, week_end))
    foods = cursor.fetchall()
    cursor.close()
    connection.close()

    for food in foods:
        food["price"] = float(food.get("price") or 0)
        food["price_display"] = format_money(food["price"])
        food["collection_time_display"] = format_collection_time(food["collection_time"])
        food["day_name"] = food["food_date"].strftime("%A")

    admin_foods = []
    regular_food_groups = {}
    for food in foods:
        if food.get("menu_type") == "Regular":
            group_key = (food["food_date"], food["food_name"])
            if group_key in regular_food_groups:
                existing = regular_food_groups[group_key]
                existing["collection_time_display"] = "Lunch and Dinner"
                continue
            food["collection_time_display"] = "Lunch and Dinner"
            regular_food_groups[group_key] = food
        admin_foods.append(food)

    weekly_menu = []
    for food in admin_foods:
        if not weekly_menu or weekly_menu[-1]["date"] != food["food_date"]:
            weekly_menu.append({
                "date": food["food_date"],
                "day_name": food["day_name"],
                "items": []
            })
        weekly_menu[-1]["items"].append(food)

    return render_template("admin/menu.html", foods=foods, weekly_menu=weekly_menu)

# -------------------- STUDENT MENU --------------------

@app.route("/admin/delete-food/<int:food_id>", methods=["POST"])
def admin_delete_food(food_id):
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        # Check whether this food has any orders
        cursor.execute(
            "SELECT menu_type, COUNT(*) AS total FROM food_menu "
            "LEFT JOIN orders ON orders.food_id = food_menu.id "
            "WHERE food_menu.id = %s GROUP BY food_menu.id, menu_type",
            (food_id,)
        )
        result = cursor.fetchone()

        if result and result["menu_type"] == "Regular":
            flash("Regular food is fixed and cannot be deleted.")
            return redirect(url_for("admin_menu"))

        if result["total"] > 0:
            flash("This food cannot be deleted because orders already exist for it.")
            return redirect(url_for("admin_menu"))

        cursor.execute(
            "DELETE FROM food_menu WHERE id = %s",
            (food_id,)
        )

        connection.commit()

        flash("Food deleted successfully.")
        return redirect(url_for("admin_menu"))

    except Exception as e:
        if connection:
            connection.rollback()

        flash(f"Error deleting food: {e}")
        return redirect(url_for("admin_menu"))

    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()

# -------------------- DELETE FOOD --------------------


@app.route("/menu")
def menu():
    if "student_id" not in session:
        return redirect(url_for("login"))

    ensure_food_schema()
    ensure_regular_menu()
    today = datetime.now().date()
    remove_expired_food()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
        SELECT * FROM food_menu
        WHERE food_date = %s AND available_quantity > 0
        ORDER BY collection_time
    """, (today,))
    food_rows = cursor.fetchall()
    cursor.close()
    connection.close()

    for food in food_rows:
        food["price"] = float(food.get("price") or 0)
        food["price_display"] = format_money(food["price"])
        food["image_url"] = (
            url_for("static", filename=food["image_path"])
            if food.get("image_path") else get_food_image_url(food["food_name"])
        )
        food["is_today"] = food["food_date"] == today
        food["collection_time_display"] = format_collection_time(food["collection_time"])
        collection_value = food["collection_time"]
        if isinstance(collection_value, timedelta):
            collection_value = (datetime.min + collection_value).time()
        elif isinstance(collection_value, datetime):
            collection_value = collection_value.time()
        order_cutoff, cutoff_message = get_order_cutoff(collection_value)
        food["order_cutoff_display"] = format_collection_time(order_cutoff)
        food["order_cutoff_message"] = cutoff_message
        food["can_order"] = order_cutoff is not None and datetime.now().time() < order_cutoff
        food["order_cutoff_iso"] = (
            datetime.combine(today, order_cutoff).strftime("%Y-%m-%dT%H:%M:%S")
            if order_cutoff is not None else ""
        )

    daily_menu = {
        "date": today,
        "day_name": today.strftime("%A"),
        "items": food_rows,
        "meal_menus": [
            {
                "name": "Lunch Menu",
                "collection_time": "12:00 PM",
                "items": [
                    food for food in food_rows
                    if food["collection_time_display"] == "12:00 PM"
                ],
            },
            {
                "name": "Dinner Menu",
                "collection_time": "9:00 PM",
                "items": [
                    food for food in food_rows
                    if food["collection_time_display"] == "9:00 PM"
                ],
            },
        ],
        "is_today": True
    }

    return render_template("menu.html", daily_menu=daily_menu, weekly_menu=[daily_menu])

# -------------------- ORDER --------------------

@app.route("/order/<int:food_id>", methods=["POST"])
def place_order(food_id):
    if "student_id" not in session:
        return redirect(url_for("login"))

    # -------------------- QUANTITY CHECK --------------------
    try:
        quantity = int(request.form["quantity"])
    except (ValueError, TypeError):
        flash("Invalid quantity.")
        return redirect(url_for("menu"))

    if quantity < 1 or quantity > 2:
        flash("Maximum quantity allowed is 2.")
        return redirect(url_for("menu"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT * FROM food_menu WHERE id = %s FOR UPDATE",
            (food_id,)
        )

        food = cursor.fetchone()

        if food is None:
            flash("Food not found.")
            return redirect(url_for("menu"))

        # -------------------- FOOD DATE CHECK --------------------
        today = datetime.now().date()

        if food["food_date"] != today:
            flash("This food is not available for today's orders.")
            return redirect(url_for("menu"))

        collection_value = food["collection_time"]
        if isinstance(collection_value, timedelta):
            collection_value = (datetime.min + collection_value).time()
        elif isinstance(collection_value, datetime):
            collection_value = collection_value.time()

        order_cutoff, cutoff_message = get_order_cutoff(collection_value)
        if order_cutoff is None:
            flash("This food has an invalid collection schedule.")
            return redirect(url_for("menu"))

        if datetime.now().time() >= order_cutoff:
            flash(cutoff_message)
            return redirect(url_for("menu"))

        # -------------------- COLLECTION TIME CONVERSION --------------------
        # collection_time = food["collection_time"]

        # # MySQL TIME can be returned as datetime.timedelta
        # if isinstance(collection_time, timedelta):
        #     total_seconds = int(collection_time.total_seconds())

        #     hours, remainder = divmod(total_seconds, 3600)
        #     minutes, seconds = divmod(remainder, 60)

        #     collection_time = time(hours, minutes, seconds)

        # # Collection should be at 12:00 PM
        # if collection_time != time(12, 0, 0):
        #     flash("This food item is not configured for the 12:00 PM collection schedule.")
        #     return redirect(url_for("menu"))

        # # -------------------- QUANTITY CHECK --------------------
        # if food["available_quantity"] < quantity:
        #     flash("Not enough food available.")
        #     return redirect(url_for("menu"))

        total_amount = float(food["price"]) * quantity

        order_number = (
            "ORD"
            + datetime.now().strftime("%Y%m%d%H%M%S")
            + str(random.randint(100, 999))
        )

        session["pending_order"] = {
    "food_id": food_id,
    "food_name": food["food_name"],
    "quantity": quantity,
    "total_amount": total_amount,
    "order_number": order_number
}

        return redirect(url_for("payment"))

    except Exception as exc:
        flash(f"Error placing order: {exc}")
        return redirect(url_for("menu"))

    finally:
        cursor.close()
        connection.close()

# -------------------- PAYMENT --------------------

@app.route("/payment")
def payment():
    if "student_id" not in session:
        return redirect(url_for("login"))
    if "pending_order" not in session:
        return redirect(url_for("menu"))
    order = session["pending_order"]
    return render_template(
        "payment.html",
        order=order,
        qr_url=url_for("static", filename="images/payment_qr.jpeg"),
    )


@app.route("/payment-qr/<order_number>")
def payment_qr(order_number):
    if "student_id" not in session:
        return redirect(url_for("login"))

    pending_order = session.get("pending_order")
    if not pending_order or pending_order.get("order_number") != order_number:
        return "Invalid payment QR request.", 400

    return redirect(url_for("static", filename="images/payment_qr.jpeg"))

# -------------------- CONFIRM ORDER --------------------
@app.route("/confirm-order", methods=["POST"])
def confirm_order():
    if "student_id" not in session or "pending_order" not in session:
        return redirect(url_for("menu"))

    payment_method = request.form.get("payment_method", "").strip()
    payment_reference = request.form.get("payment_reference", "").strip()

    if payment_method not in ("online", "cash"):
        flash("Choose online payment or cash on collection.")
        return redirect(url_for("payment"))

    if payment_method == "online" and len(payment_reference) < 6:
        flash("Enter the transaction reference from your payment app.")
        return redirect(url_for("payment"))

    ensure_payment_schema()

    # -------------------- ORDER TIME CHECK --------------------
    # now = datetime.now()
    # order_start = time(10, 0, 0)
    # order_end = time(11, 0, 0)

    # if now.time() < order_start:
    #     flash("Lunch ordering starts at 10:00 AM.")
    #     session.pop("pending_order", None)
    #     return redirect(url_for("menu"))

    # if now.time() >= order_end:
    #     flash("Lunch ordering is closed. Orders are accepted only from 10:00 AM to 11:00 AM.")
    #     session.pop("pending_order", None)
    #     return redirect(url_for("menu"))

    pending = session["pending_order"]
    payment_status = "Pending Verification" if payment_method == "online" else "Cash on Collection"
    payment_method_label = "Online Payment" if payment_method == "online" else "Cash on Collection"

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        connection.start_transaction()

        cursor.execute(
            "SELECT * FROM food_menu WHERE id = %s FOR UPDATE",
            (pending["food_id"],)
        )

        food = cursor.fetchone()

        if food is None:
            raise ValueError("Food not found.")

        cursor.execute(
            "            SELECT id FROM students WHERE id = %s",
            (session["student_id"],)
        )
        student = cursor.fetchone()
        if student is None:
            raise ValueError("Student account not found.")

        # -------------------- FOOD DATE CHECK --------------------
        today = datetime.now().date()

        if food["food_date"] != today:
            raise ValueError("This food is not available for today's orders.")

        # -------------------- COLLECTION TIME CONVERSION --------------------
        # collection_time = food["collection_time"]

        # if isinstance(collection_time, timedelta):
        #     total_seconds = int(collection_time.total_seconds())

        #     hours, remainder = divmod(total_seconds, 3600)
        #     minutes, seconds = divmod(remainder, 60)

        #     collection_time = time(hours, minutes, seconds)

        # # Collection must be 12:00 PM
        # if collection_time != time(12, 0, 0):
        #     raise ValueError(
        #         "This food item is not configured for the 12:00 PM collection schedule."
        #     )

        # -------------------- QUANTITY CHECK --------------------
        if food["available_quantity"] < pending["quantity"]:
            raise ValueError("Food is no longer available.")

        # -------------------- CREATE ORDER --------------------
        cursor.execute("""
            INSERT INTO orders
            (order_number, student_id, food_id, quantity,
             total_amount, order_date, status, payment_method,
             payment_reference, payment_status, paid_at)
            VALUES (%s, %s, %s, %s, %s, %s, 'Confirmed', %s, %s, %s, NULL)
        """, (
            pending["order_number"],
            session["student_id"],
            pending["food_id"],
            pending["quantity"],
            pending["total_amount"],
            food["food_date"],
            payment_method_label,
            payment_reference or None,
            payment_status
        ))

        order_id = cursor.lastrowid

        # -------------------- REDUCE FOOD QUANTITY --------------------
        cursor.execute("""
            UPDATE food_menu
            SET available_quantity = available_quantity - %s
            WHERE id = %s
        """, (
            pending["quantity"],
            pending["food_id"]
        ))

        # -------------------- GENERATE OTP --------------------
        otp = str(random.randint(100000, 999999))

        cursor.execute("""
            INSERT INTO order_otp (order_id, otp)
            VALUES (%s, %s)
        """, (
            order_id,
            otp
        ))

        connection.commit()

    except Exception as exc:
        connection.rollback()
        flash(str(exc))
        return redirect(url_for("menu"))

    finally:
        cursor.close()
        connection.close()

    # Remove pending order
    session.pop("pending_order", None)

    # Store order information for success page
    session["last_order"] = {
        "order_number": pending["order_number"],
        "otp": otp,
        "food_name": food["food_name"],
        "quantity": pending["quantity"],
        "total_amount": pending["total_amount"],
        "payment_method": payment_method_label,
        "payment_status": payment_status,
    }

    return redirect(url_for("order_success"))

@app.route("/order_success")
def order_success():
    if "student_id" not in session:
        return redirect(url_for("login"))
    order = session.get("last_order")
    if order is None:
        return redirect(url_for("menu"))
    return render_template("order_success.html", order=order)

# -------------------- MY ORDERS / CANCEL --------------------

@app.route("/my-orders")
def my_orders():
    if "student_id" not in session:
        return redirect(url_for("login"))

    remove_old_orders()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
        SELECT o.*, f.food_name, f.collection_time, ot.otp, ot.verified
        FROM orders o
        JOIN food_menu f ON o.food_id = f.id
        LEFT JOIN order_otp ot ON o.id = ot.order_id
        WHERE o.student_id = %s
        ORDER BY o.id DESC
    """, (session["student_id"],))
    orders = cursor.fetchall()
    cursor.close()
    connection.close()

    for order in orders:
        order["placed_at_display"] = format_order_timestamp(order["created_at"])

    return render_template("my_orders.html", orders=orders)

@app.route("/admin/orders/<int:order_id>/verify-payment", methods=["POST"])
def verify_payment(order_id):
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_payment_schema()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute("""
            SELECT payment_method, payment_status, status
            FROM orders
            WHERE id = %s
            FOR UPDATE
        """, (order_id,))
        order = cursor.fetchone()
        if order is None:
            flash("Order not found.")
        elif order["payment_method"] != "Online Payment":
            flash("Cash on collection orders do not need online payment verification.")
        elif order["payment_status"] != "Pending Verification":
            flash("This payment is already verified or no longer pending.")
        elif order["status"] == "Cancelled":
            flash("Cancelled orders cannot be paid.")
        else:
            cursor.execute("""
                UPDATE orders
                SET payment_status = 'Paid', paid_at = NOW()
                WHERE id = %s
            """, (order_id,))
            connection.commit()
            flash("Online payment verified. The order is now marked Paid.")
    except Exception as exc:
        connection.rollback()
        flash(f"Payment verification failed: {exc}")
    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("admin_orders"))

# -------------------- CANCEL ORDER --------------------

@app.route("/cancel-order/<int:order_id>", methods=["POST"])
def cancel_order(order_id):
    if "student_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        connection.start_transaction()

        cursor.execute("""
            SELECT o.*, f.food_date, f.collection_time
            FROM orders o
            JOIN food_menu f ON o.food_id = f.id
            WHERE o.id = %s AND o.student_id = %s
            FOR UPDATE
        """, (
            order_id,
            session["student_id"]
        ))

        order = cursor.fetchone()

        if order is None:
            raise ValueError("Order not found.")

        if order["status"] != "Confirmed":
            raise ValueError("This order cannot be cancelled.")

        # -------------------- 30 MINUTE CANCELLATION LIMIT --------------------

        order_time = order["created_at"]

        if datetime.now() >= order_time + timedelta(minutes=30):
         raise ValueError(
            "Order cannot be cancelled after 30 minutes."
    )

        # -------------------- COLLECTION TIME CONVERSION --------------------

        # collection_time = order["collection_time"]

        # if isinstance(collection_time, timedelta):
        #     total_seconds = int(collection_time.total_seconds())

        #     hours, remainder = divmod(total_seconds, 3600)
        #     minutes, seconds = divmod(remainder, 60)

        #     collection_time = time(hours, minutes, seconds)

        # collection_datetime = datetime.combine(
        #     order["food_date"],
        #     collection_time
        # )

        # # Cancellation closes when collection starts
        # if datetime.now() >= collection_datetime:
        #     raise ValueError(
        #         "Order cannot be cancelled after collection starts at 12:00 PM."
        #     )

        # -------------------- CANCEL ORDER --------------------
        cursor.execute(
            "UPDATE orders SET status = 'Cancelled' WHERE id = %s",
            (order_id,)
        )

        # Return quantity to food menu
        cursor.execute("""
            UPDATE food_menu
            SET available_quantity = available_quantity + %s
            WHERE id = %s
        """, (
            order["quantity"],
            order["food_id"]
        ))

        connection.commit()

    except Exception as exc:
        connection.rollback()
        flash(str(exc))

    else:
        flash("Order cancelled successfully.")

    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("my_orders"))

# -------------------- ADMIN ORDERS / OTP --------------------

@app.route("/admin/orders")
def admin_orders():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_payment_schema()
    remove_old_orders()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
         SELECT o.*, s.email AS student_email, f.food_name,
             f.food_date, f.collection_time, ot.otp, ot.verified
        FROM orders o
        JOIN students s ON o.student_id = s.id
        JOIN food_menu f ON o.food_id = f.id
        LEFT JOIN order_otp ot ON o.id = ot.order_id
        WHERE o.status = 'Confirmed'
        ORDER BY o.id DESC
    """)
    orders = cursor.fetchall()
    cursor.close()
    connection.close()

    for order in orders:
        order["collection_time_display"] = format_collection_time(order["collection_time"])
        order["placed_at_display"] = format_order_timestamp(order["created_at"])
        order["payment_display"] = format_payment_display(
            order.get("payment_method"),
            order.get("payment_status"),
            order.get("payment_reference"),
            order.get("total_amount")
        )

    return render_template("admin/orders.html", orders=orders)

@app.route("/admin/orders/verified")
def verified_orders():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    ensure_payment_schema()
    remove_old_orders()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    cursor.execute("""
         SELECT o.*, s.email AS student_email, f.food_name,
             f.food_date, f.collection_time, ot.otp, ot.verified
        FROM orders o
        JOIN students s ON o.student_id = s.id
        JOIN food_menu f ON o.food_id = f.id
        LEFT JOIN order_otp ot ON o.id = ot.order_id
        WHERE o.status = 'Verified'
        ORDER BY o.id DESC
    """)
    orders = cursor.fetchall()
    cursor.close()
    connection.close()

    for order in orders:
        order["collection_time_display"] = format_collection_time(order["collection_time"])
        order["placed_at_display"] = format_order_timestamp(order["created_at"])
        order["payment_display"] = format_payment_display(
            order.get("payment_method"),
            order.get("payment_status"),
            order.get("payment_reference"),
            order.get("total_amount")
        )

    return render_template("admin/verified_orders.html", orders=orders)

# -------------------- VERIFY OTP --------------------
@app.route("/admin/verify-otp", methods=["GET", "POST"])
def verify_otp():
    if "admin_id" not in session:
        return redirect(url_for("admin_login"))

    result = None
    error = None

    ensure_payment_schema()

    if request.method == "POST":

        # # -------------------- COLLECTION TIME CHECK --------------------
        # now = datetime.now()
        # collection_start = time(12, 0, 0)
        # collection_end = time(14, 0, 0)

        # if now.time() < collection_start:
        #     error = "Food collection starts at 12:00 PM."

        #     return render_template(
        #         "admin/verify_otp.html",
        #         result=result,
        #         error=error
        #     )

        # if now.time() >= collection_end:
        #     error = "Canteen is closed. Food collection ended at 2:00 PM."

        #     return render_template(
        #         "admin/verify_otp.html",
        #         result=result,
        #         error=error
        #    )

        # -------------------- GET OTP --------------------
        otp = request.form.get("otp", "").strip()

        if not otp:
            error = "Please enter the OTP."

            return render_template(
                "admin/verify_otp.html",
                result=result,
                error=error
            )

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:
            cursor.execute("""
                SELECT o.id,
                       o.order_number,
                       o.quantity,
                       o.total_amount,
                       o.payment_method,
                       o.payment_status,
                       o.status,
                       o.created_at,
                       s.email AS student_email,
                       f.food_name,
                       f.food_date,
                       f.collection_time,
                       ot.otp,
                       ot.verified,
                       ot.verified_at
                FROM order_otp ot
                JOIN orders o ON ot.order_id = o.id
                JOIN students s ON o.student_id = s.id
                JOIN food_menu f ON o.food_id = f.id
                WHERE ot.otp = %s
            """, (otp,))

            order = cursor.fetchone()

            if order is not None:
                order["placed_at_display"] = format_order_timestamp(order["created_at"])

            if order is None:
                error = "Invalid OTP."

            elif order["verified"]:
                error = "This OTP has already been verified."

            elif order["status"] == "Cancelled":
                error = "This order has been cancelled."

            elif (order["payment_method"] == "Online Payment"
                  and order["payment_status"] != "Paid"):
                error = "Online payment is not verified yet. Verify the payment before collection."

            else:
                # -------------------- VERIFY OTP --------------------
                verified_at = datetime.now()
                cursor.execute("""
                    UPDATE order_otp
                    SET verified = TRUE,
                        verified_at = %s
                    WHERE otp = %s
                """, (verified_at, otp))

                cursor.execute("""
                    UPDATE orders
                    SET status = 'Verified'
                    WHERE id = %s
                """, (order["id"],))

                connection.commit()

                order["verified"] = True
                order["status"] = "Verified"
                order["verified_at"] = verified_at
                order["verified_at_display"] = format_order_timestamp(verified_at)
                order["placed_at_display"] = format_order_timestamp(order["created_at"])

                result = order

        except Exception as exc:
            connection.rollback()
            error = f"Database error: {exc}"

        finally:
            cursor.close()
            connection.close()

    return render_template(
        "admin/verify_otp.html",
        result=result,
        error=error
    )

# -------------------- STUDENT PROFILE --------------------

@app.route("/profile", methods=["GET", "POST"])
def profile():
    if "student_id" not in session:
        return redirect(url_for("login"))

    ensure_student_schema()
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":
        name = request.form["name"].strip()
        department = request.form["department"].strip()
        phone = request.form["phone"].strip()
        address = request.form["address"].strip()

        if not name or not department or not phone or not address:
            cursor.close()
            connection.close()
            return render_template(
                "profile.html",
                student=request.form,
                error="All profile fields are required."
            )

        cursor.execute("""
            UPDATE students
            SET name = %s, department = %s, phone = %s, address = %s
            WHERE id = %s
        """, (name, department, phone, address, session["student_id"]))
        connection.commit()
        submitted = True
    else:
        submitted = False

    cursor.execute("""
        SELECT id, email, name, department, phone, address
        FROM students
        WHERE id = %s
    """, (session["student_id"],))
    student = cursor.fetchone()
    cursor.close()
    connection.close()

    return render_template("profile.html", student=student, submitted=submitted)


@app.route("/contact")
def contact():
    return redirect(url_for("profile"))

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")