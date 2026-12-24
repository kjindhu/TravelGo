"""TravelGo — Full-Stack Cloud-Based Travel Booking Web Application.

Built with Python Flask, Bootstrap 5, JavaScript, Jinja2, and AWS (boto3).
Ready for Amazon DynamoDB, Amazon SNS, IAM Role authentication, and EC2 hosting.
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from data.sample_data import (
    BUS_SEAT_LAYOUT,
    CITIES,
    POPULAR_BUS_ROUTES,
    POPULAR_FLIGHT_ROUTES,
    POPULAR_TRAIN_ROUTES,
    SAMPLE_HOTELS,
    get_bus_by_id,
    get_flight_by_id,
    get_hotel_by_id,
    get_train_by_id,
    search_buses,
    search_flights,
    search_hotels,
    search_trains,
)
from services.dynamodb_service import DataStoreError, DynamoDBService
from services.sns_service import SNSService

# Configure structured application logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("travelgo")

# Email and phone validation patterns
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+\-\s()]{8,15}$")
ALL_VALID_SEATS = {seat for row in BUS_SEAT_LAYOUT for seat in row}


def create_app(config_class=Config) -> Flask:
    """Application factory so TravelGo works cleanly in dev and Gunicorn/EC2."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Initialize backend services (DynamoDB or local JSON fallback, plus SNS)
    db_service = DynamoDBService(config_class)
    sns_service = SNSService(config_class)

    # Store service instances on app.extensions for easy inspection/testing
    app.extensions["db_service"] = db_service
    app.extensions["sns_service"] = sns_service

    # ------------------------------------------------------------------
    # Helper utilities
    # ------------------------------------------------------------------
    def get_csrf_token() -> str:
        """Return or create a per-session CSRF token."""
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(24)
        return session["csrf_token"]

    def validate_csrf() -> bool:
        """Verify submitted CSRF token matches the current user session."""
        expected = session.get("csrf_token")
        provided = request.form.get("csrf_token", "")
        return bool(expected and provided and secrets.compare_digest(expected, provided))

    def is_safe_next_url(target: str | None) -> bool:
        """Ensure redirect targets stay inside this application."""
        if not target:
            return False
        parsed = urlparse(target)
        return not parsed.scheme and not parsed.netloc and target.startswith("/") and not target.startswith("//")

    def parse_iso_date(value: str | None, fallback: date | None = None) -> date | None:
        """Safely parse YYYY-MM-DD date strings."""
        if not value:
            return fallback
        try:
            return datetime.strptime(value.strip(), "%Y-%m-%d").date()
        except ValueError:
            return None

    def generate_booking_id(prefix: str) -> str:
        """Generate a short, readable, unique booking identifier."""
        return f"TG-{prefix}-{secrets.token_hex(3).upper()}"

    def current_user_dict() -> dict | None:
        """Return minimal session user info if logged in."""
        if "user_email" not in session:
            return None
        return {
            "email": session["user_email"],
            "full_name": session.get("user_name", "Traveler"),
            "user_id": session.get("user_id", ""),
        }

    def login_required(view):
        """Redirect anonymous visitors to the login page while preserving target URL."""
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "user_email" not in session:
                flash("Please log in to continue with your booking.", "warning")
                return redirect(url_for("login", next=request.full_path))
            return view(*args, **kwargs)

        return wrapped

    @app.before_request
    def csrf_protect_posts():
        """Enforce CSRF token checks on every POST request."""
        if request.method == "POST":
            if not validate_csrf():
                flash("Your session form expired for security. Please try again.", "danger")
                return redirect(request.referrer or url_for("index"))

    @app.context_processor
    def inject_globals():
        """Make common helpers and status info available to all Jinja2 templates."""
        return {
            "csrf_token": get_csrf_token,
            "current_user": current_user_dict(),
            "currency": app.config["CURRENCY_SYMBOL"],
            "storage_status": db_service.get_storage_status(),
            "sns_status": sns_service.get_status(),
            "today_iso": date.today().isoformat(),
            "tomorrow_iso": (date.today() + timedelta(days=1)).isoformat(),
            "cities": CITIES,
        }

    @app.template_filter("inr")
    def format_currency(value) -> str:
        """Format numbers cleanly as whole-unit currency strings (e.g., ₹1,299)."""
        try:
            amount = float(value)
            if amount.is_integer():
                return f"{app.config['CURRENCY_SYMBOL']}{int(amount):,}"
            return f"{app.config['CURRENCY_SYMBOL']}{amount:,.2f}"
        except (TypeError, ValueError):
            return f"{app.config['CURRENCY_SYMBOL']}0"

    @app.template_filter("pretty_dt")
    def format_iso_datetime(value: str | None) -> str:
        """Format UTC ISO timestamp into a readable display string."""
        if not value:
            return "—"
        try:
            dt = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
            return dt.strftime("%d %b %Y, %I:%M %p UTC")
        except ValueError:
            return value

    # ------------------------------------------------------------------
    # Health check endpoint (useful for EC2 / Load Balancer monitoring)
    # ------------------------------------------------------------------
    @app.route("/api/health")
    def health():
        return jsonify(
            {
                "status": "ok",
                "app": "TravelGo",
                "storage": db_service.get_storage_status()["mode"],
                "sns": sns_service.get_status()["mode"],
            }
        )

    # ------------------------------------------------------------------
    # Homepage
    # ------------------------------------------------------------------
    @app.route("/")
    def index():
        featured_hotels = SAMPLE_HOTELS[:4]
        return render_template(
            "index.html",
            featured_hotels=featured_hotels,
            popular_bus_routes=POPULAR_BUS_ROUTES,
            popular_train_routes=POPULAR_TRAIN_ROUTES,
            popular_flight_routes=POPULAR_FLIGHT_ROUTES,
        )

    # ------------------------------------------------------------------
    # Authentication: Register, Login, Logout, Profile
    # ------------------------------------------------------------------
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if "user_email" in session:
            return redirect(url_for("index"))

        form_data = {"full_name": "", "email": "", "phone": "", "city": ""}
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            phone = request.form.get("phone", "").strip()
            city = request.form.get("city", "").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            form_data = {
                "full_name": full_name,
                "email": email,
                "phone": phone,
                "city": city,
            }

            errors = []
            if len(full_name) < 2:
                errors.append("Please enter your full name (at least 2 characters).")
            if not EMAIL_RE.match(email):
                errors.append("Please enter a valid email address.")
            if not PHONE_RE.match(phone):
                errors.append("Please enter a valid phone number.")
            if len(password) < 6:
                errors.append("Password must be at least 6 characters long.")
            if password != confirm_password:
                errors.append("Passwords do not match.")

            if errors:
                for msg in errors:
                    flash(msg, "danger")
                return render_template("register.html", form_data=form_data), 400

            try:
                user_record = {
                    "user_id": str(uuid.uuid4()),
                    "full_name": full_name,
                    "email": email,
                    "phone": phone,
                    "city": city or "Not specified",
                    "password_hash": generate_password_hash(password),
                }
                created = db_service.create_user(user_record)
                session.clear()
                session["user_email"] = created["email"]
                session["user_name"] = created["full_name"]
                session["user_id"] = created["user_id"]
                session["csrf_token"] = secrets.token_hex(24)
                flash(
                    f"Welcome to TravelGo, {created['full_name']}! Your account is ready.",
                    "success",
                )
                return redirect(url_for("index"))
            except ValueError as exc:
                flash(str(exc), "warning")
                return render_template("register.html", form_data=form_data), 409
            except DataStoreError as exc:
                flash(str(exc), "danger")
                return render_template("register.html", form_data=form_data), 500

        return render_template("register.html", form_data=form_data)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if "user_email" in session:
            return redirect(url_for("index"))

        next_url = request.args.get("next") or request.form.get("next") or ""
        email_value = ""

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            email_value = email

            if not email or not password:
                flash("Please enter both your email address and password.", "danger")
                return render_template("login.html", email_value=email_value, next_url=next_url), 400

            try:
                user = db_service.get_user_by_email(email)
            except DataStoreError as exc:
                flash(str(exc), "danger")
                return render_template("login.html", email_value=email_value, next_url=next_url), 500

            if not user or not check_password_hash(user.get("password_hash", ""), password):
                flash("Invalid email or password. Please try again.", "danger")
                return render_template("login.html", email_value=email_value, next_url=next_url), 401

            session.clear()
            session["user_email"] = user["email"]
            session["user_name"] = user.get("full_name", "Traveler")
            session["user_id"] = user.get("user_id", "")
            session["csrf_token"] = secrets.token_hex(24)

            flash(f"Welcome back, {session['user_name']}!", "success")
            if is_safe_next_url(next_url):
                return redirect(next_url)
            return redirect(url_for("index"))

        return render_template("login.html", email_value=email_value, next_url=next_url)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out securely.", "info")
        return redirect(url_for("index"))

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        email = session["user_email"]
        try:
            user = db_service.get_user_by_email(email)
            bookings = db_service.get_user_bookings(email)
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("index"))

        if not user:
            session.clear()
            flash("Your account could not be found. Please sign in again.", "warning")
            return redirect(url_for("login"))

        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()
            city = request.form.get("city", "").strip()

            if len(full_name) < 2:
                flash("Full name must be at least 2 characters.", "danger")
            elif not PHONE_RE.match(phone):
                flash("Please enter a valid phone number.", "danger")
            else:
                try:
                    user = db_service.update_user_profile(email, full_name, phone, city)
                    session["user_name"] = user["full_name"]
                    flash("Profile details updated successfully.", "success")
                except (DataStoreError, ValueError) as exc:
                    flash(str(exc), "danger")

        stats = {
            "total": len(bookings),
            "confirmed": sum(1 for b in bookings if b.get("status") == "Confirmed"),
            "cancelled": sum(1 for b in bookings if b.get("status") == "Cancelled"),
            "total_spent": sum(
                b.get("total_price", 0) for b in bookings if b.get("status") == "Confirmed"
            ),
        }
        return render_template("profile.html", user=user, stats=stats)

    # ------------------------------------------------------------------
    # Bus Search & Interactive Seat Selection
    # ------------------------------------------------------------------
    @app.route("/buses")
    def buses():
        source = request.args.get("source", "").strip()
        destination = request.args.get("destination", "").strip()
        raw_date = request.args.get("travel_date", "").strip()
        travel_date_obj = parse_iso_date(raw_date, fallback=date.today())

        if travel_date_obj is None:
            flash("Invalid travel date selected. Showing results for today.", "warning")
            travel_date_obj = date.today()
        travel_date_str = travel_date_obj.isoformat()

        results = search_buses(source, destination)
        for bus in results:
            try:
                taken = db_service.get_booked_seats(bus["id"], travel_date_str)
            except DataStoreError:
                taken = set()
            bus["available_seats"] = max(0, bus["total_seats"] - len(taken))
            bus["booked_count"] = len(taken)

        return render_template(
            "buses.html",
            buses=results,
            source=source,
            destination=destination,
            travel_date=travel_date_str,
            searched=bool(source or destination or raw_date),
            popular_routes=POPULAR_BUS_ROUTES,
        )

    @app.route("/buses/<bus_id>/seats", methods=["GET", "POST"])
    @login_required
    def bus_seat_selection(bus_id: str):
        bus = get_bus_by_id(bus_id)
        if not bus:
            abort(404)

        raw_date = (
            request.form.get("travel_date")
            if request.method == "POST"
            else request.args.get("travel_date")
        )
        travel_date_obj = parse_iso_date(raw_date, fallback=date.today())
        if travel_date_obj is None or travel_date_obj < date.today():
            flash("Please choose a valid travel date (today or later).", "warning")
            travel_date_obj = date.today()
        travel_date_str = travel_date_obj.isoformat()

        try:
            booked_seats = db_service.get_booked_seats(bus["id"], travel_date_str)
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("buses", source=bus["source"], destination=bus["destination"]))

        if request.method == "POST":
            selected_raw = request.form.get("selected_seats", "").strip()
            selected_seats = sorted({s.strip().upper() for s in selected_raw.split(",") if s.strip()})
            passenger_name = request.form.get("passenger_name", "").strip()
            passenger_age = request.form.get("passenger_age", "").strip()
            passenger_gender = request.form.get("passenger_gender", "Prefer not to say").strip()
            passenger_phone = request.form.get("passenger_phone", "").strip()

            errors = []
            if not selected_seats:
                errors.append("Please select at least one seat from the bus map.")
            elif len(selected_seats) > app.config["MAX_BUS_SEATS_PER_BOOKING"]:
                errors.append(
                    f"You can book at most {app.config['MAX_BUS_SEATS_PER_BOOKING']} seats per booking."
                )
            elif any(s not in ALL_VALID_SEATS for s in selected_seats):
                errors.append("One or more selected seats are invalid.")
            elif any(s in booked_seats for s in selected_seats):
                overlap = ", ".join(s for s in selected_seats if s in booked_seats)
                errors.append(f"Seat(s) {overlap} were just booked. Please pick other seats.")

            if len(passenger_name) < 2:
                errors.append("Please enter the primary passenger's full name.")
            try:
                age_val = int(passenger_age)
                if age_val < 1 or age_val > 120:
                    raise ValueError
            except ValueError:
                age_val = 0
                errors.append("Please enter a valid passenger age (1–120).")
            if not PHONE_RE.match(passenger_phone):
                errors.append("Please enter a valid contact phone number.")

            if errors:
                for msg in errors:
                    flash(msg, "danger")
                return render_template(
                    "seat_selection.html",
                    bus=bus,
                    travel_date=travel_date_str,
                    seat_layout=BUS_SEAT_LAYOUT,
                    booked_seats=booked_seats,
                    max_seats=app.config["MAX_BUS_SEATS_PER_BOOKING"],
                    selected_seats=selected_seats,
                ), 400

            # Server-side price calculation (never trust client price)
            total_price = int(bus["price"]) * len(selected_seats)
            booking_id = generate_booking_id("BUS")
            booking = {
                "booking_id": booking_id,
                "user_email": session["user_email"],
                "booking_type": "Bus",
                "service_id": bus["id"],
                "title": bus["name"],
                "subtitle": f"{bus['operator']} · {bus['bus_type']}",
                "source": bus["source"],
                "destination": bus["destination"],
                "route_label": f"{bus['source']} → {bus['destination']}",
                "travel_date": travel_date_str,
                "departure_time": bus["departure_time"],
                "arrival_time": bus["arrival_time"],
                "duration": bus["duration"],
                "boarding_point": bus["boarding_point"],
                "dropping_point": bus["dropping_point"],
                "seats": selected_seats,
                "passenger_count": len(selected_seats),
                "passenger_name": passenger_name,
                "passenger_age": age_val,
                "passenger_gender": passenger_gender,
                "passenger_phone": passenger_phone,
                "unit_price": int(bus["price"]),
                "total_price": total_price,
                "status": "Confirmed",
            }

            try:
                db_service.create_booking(booking)
                notify = sns_service.send_booking_confirmation(
                    session["user_email"], session["user_name"], booking
                )
                session[f"notify_{booking_id}"] = notify["detail"]
                flash(f"Bus booking {booking_id} confirmed!", "success")
                return redirect(url_for("booking_summary", booking_id=booking_id))
            except DataStoreError as exc:
                flash(str(exc), "danger")
                return redirect(url_for("bus_seat_selection", bus_id=bus_id, travel_date=travel_date_str))

        return render_template(
            "seat_selection.html",
            bus=bus,
            travel_date=travel_date_str,
            seat_layout=BUS_SEAT_LAYOUT,
            booked_seats=booked_seats,
            max_seats=app.config["MAX_BUS_SEATS_PER_BOOKING"],
            selected_seats=[],
        )

    # ------------------------------------------------------------------
    # Train Search & Booking
    # ------------------------------------------------------------------
    @app.route("/trains")
    def trains():
        source = request.args.get("source", "").strip()
        destination = request.args.get("destination", "").strip()
        raw_date = request.args.get("journey_date", "").strip()
        journey_date_obj = parse_iso_date(raw_date, fallback=date.today())
        if journey_date_obj is None:
            flash("Invalid journey date. Showing results for today.", "warning")
            journey_date_obj = date.today()
        journey_date_str = journey_date_obj.isoformat()

        results = search_trains(source, destination)
        return render_template(
            "trains.html",
            trains=results,
            source=source,
            destination=destination,
            journey_date=journey_date_str,
            max_passengers=app.config["MAX_PASSENGERS_PER_BOOKING"],
            searched=bool(source or destination or raw_date),
            popular_routes=POPULAR_TRAIN_ROUTES,
        )

    @app.route("/trains/book", methods=["POST"])
    @login_required
    def book_train():
        train_id = request.form.get("train_id", "").strip()
        train = get_train_by_id(train_id)
        if not train:
            flash("Selected train was not found.", "danger")
            return redirect(url_for("trains"))

        journey_date_obj = parse_iso_date(request.form.get("journey_date"), fallback=None)
        travel_class = request.form.get("travel_class", "").strip()
        passenger_name = request.form.get("passenger_name", "").strip()
        passenger_age = request.form.get("passenger_age", "").strip()
        passenger_gender = request.form.get("passenger_gender", "Prefer not to say").strip()
        passenger_phone = request.form.get("passenger_phone", "").strip()

        try:
            passenger_count = int(request.form.get("passenger_count", "1"))
        except ValueError:
            passenger_count = 0

        if journey_date_obj is None or journey_date_obj < date.today():
            flash("Please select a valid journey date (today or later).", "danger")
            return redirect(url_for("trains", source=train["source"], destination=train["destination"]))
        if travel_class not in train["classes"]:
            flash("Please choose a valid coach class.", "danger")
            return redirect(url_for("trains", source=train["source"], destination=train["destination"]))
        if not (1 <= passenger_count <= app.config["MAX_PASSENGERS_PER_BOOKING"]):
            flash(
                f"Passenger count must be between 1 and {app.config['MAX_PASSENGERS_PER_BOOKING']}.",
                "danger",
            )
            return redirect(url_for("trains", source=train["source"], destination=train["destination"]))
        if len(passenger_name) < 2 or not PHONE_RE.match(passenger_phone):
            flash("Please enter a valid passenger name and phone number.", "danger")
            return redirect(url_for("trains", source=train["source"], destination=train["destination"]))
        try:
            age_val = int(passenger_age)
            if age_val < 1 or age_val > 120:
                raise ValueError
        except ValueError:
            flash("Please enter a valid passenger age (1–120).", "danger")
            return redirect(url_for("trains", source=train["source"], destination=train["destination"]))

        unit_price = int(train["classes"][travel_class])
        booking_id = generate_booking_id("TRN")
        booking = {
            "booking_id": booking_id,
            "user_email": session["user_email"],
            "booking_type": "Train",
            "service_id": train["id"],
            "title": f"{train['name']} ({train['number']})",
            "subtitle": f"Train #{train['number']} · {travel_class}",
            "source": train["source"],
            "destination": train["destination"],
            "route_label": f"{train['source']} → {train['destination']}",
            "travel_date": journey_date_obj.isoformat(),
            "departure_time": train["departure_time"],
            "arrival_time": train["arrival_time"],
            "duration": train["duration"],
            "travel_class": travel_class,
            "passenger_count": passenger_count,
            "passenger_name": passenger_name,
            "passenger_age": age_val,
            "passenger_gender": passenger_gender,
            "passenger_phone": passenger_phone,
            "unit_price": unit_price,
            "total_price": unit_price * passenger_count,
            "status": "Confirmed",
        }

        try:
            db_service.create_booking(booking)
            notify = sns_service.send_booking_confirmation(
                session["user_email"], session["user_name"], booking
            )
            session[f"notify_{booking_id}"] = notify["detail"]
            flash(f"Train booking {booking_id} confirmed!", "success")
            return redirect(url_for("booking_summary", booking_id=booking_id))
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("trains"))

    # ------------------------------------------------------------------
    # Flight Search & Booking
    # ------------------------------------------------------------------
    @app.route("/flights")
    def flights():
        source = request.args.get("source", "").strip()
        destination = request.args.get("destination", "").strip()
        raw_date = request.args.get("departure_date", "").strip()
        dep_date_obj = parse_iso_date(raw_date, fallback=date.today())
        if dep_date_obj is None:
            flash("Invalid departure date. Showing results for today.", "warning")
            dep_date_obj = date.today()
        dep_date_str = dep_date_obj.isoformat()

        results = search_flights(source, destination)
        return render_template(
            "flights.html",
            flights=results,
            source=source,
            destination=destination,
            departure_date=dep_date_str,
            max_passengers=app.config["MAX_PASSENGERS_PER_BOOKING"],
            searched=bool(source or destination or raw_date),
            popular_routes=POPULAR_FLIGHT_ROUTES,
        )

    @app.route("/flights/book", methods=["POST"])
    @login_required
    def book_flight():
        flight_id = request.form.get("flight_id", "").strip()
        flight = get_flight_by_id(flight_id)
        if not flight:
            flash("Selected flight was not found.", "danger")
            return redirect(url_for("flights"))

        dep_date_obj = parse_iso_date(request.form.get("departure_date"), fallback=None)
        cabin_class = request.form.get("cabin_class", "Economy").strip()
        passenger_name = request.form.get("passenger_name", "").strip()
        passenger_age = request.form.get("passenger_age", "").strip()
        passenger_phone = request.form.get("passenger_phone", "").strip()

        cabin_multipliers = {"Economy": 1.0, "Premium Economy": 1.35, "Business": 2.1}
        if cabin_class not in cabin_multipliers:
            cabin_class = "Economy"

        try:
            passenger_count = int(request.form.get("passenger_count", "1"))
        except ValueError:
            passenger_count = 0

        if dep_date_obj is None or dep_date_obj < date.today():
            flash("Please choose a valid departure date (today or later).", "danger")
            return redirect(url_for("flights", source=flight["source"], destination=flight["destination"]))
        if not (1 <= passenger_count <= app.config["MAX_PASSENGERS_PER_BOOKING"]):
            flash(
                f"Passenger count must be between 1 and {app.config['MAX_PASSENGERS_PER_BOOKING']}.",
                "danger",
            )
            return redirect(url_for("flights", source=flight["source"], destination=flight["destination"]))
        if len(passenger_name) < 2 or not PHONE_RE.match(passenger_phone):
            flash("Please enter a valid passenger name and phone number.", "danger")
            return redirect(url_for("flights", source=flight["source"], destination=flight["destination"]))
        try:
            age_val = int(passenger_age)
            if age_val < 1 or age_val > 120:
                raise ValueError
        except ValueError:
            flash("Please enter a valid passenger age (1–120).", "danger")
            return redirect(url_for("flights", source=flight["source"], destination=flight["destination"]))

        unit_price = round(int(flight["price"]) * cabin_multipliers[cabin_class])
        booking_id = generate_booking_id("FLT")
        booking = {
            "booking_id": booking_id,
            "user_email": session["user_email"],
            "booking_type": "Flight",
            "service_id": flight["id"],
            "title": f"{flight['airline']} ({flight['flight_number']})",
            "subtitle": f"{flight['source_code']} → {flight['destination_code']} · {cabin_class}",
            "source": flight["source"],
            "destination": flight["destination"],
            "route_label": f"{flight['source']} ({flight['source_code']}) → {flight['destination']} ({flight['destination_code']})",
            "travel_date": dep_date_obj.isoformat(),
            "departure_time": flight["departure_time"],
            "arrival_time": flight["arrival_time"],
            "duration": flight["duration"],
            "travel_class": cabin_class,
            "baggage": flight["baggage"],
            "passenger_count": passenger_count,
            "passenger_name": passenger_name,
            "passenger_age": age_val,
            "passenger_phone": passenger_phone,
            "unit_price": unit_price,
            "total_price": unit_price * passenger_count,
            "status": "Confirmed",
        }

        try:
            db_service.create_booking(booking)
            notify = sns_service.send_booking_confirmation(
                session["user_email"], session["user_name"], booking
            )
            session[f"notify_{booking_id}"] = notify["detail"]
            flash(f"Flight booking {booking_id} confirmed!", "success")
            return redirect(url_for("booking_summary", booking_id=booking_id))
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("flights"))

    # ------------------------------------------------------------------
    # Hotel Search & Booking
    # ------------------------------------------------------------------
    @app.route("/hotels")
    def hotels():
        city = request.args.get("city", "").strip()
        category = request.args.get("category", "All").strip()
        if category not in {"All", "Luxury", "Budget"}:
            category = "All"

        check_in_obj = parse_iso_date(request.args.get("check_in"), fallback=date.today())
        if check_in_obj is None:
            check_in_obj = date.today()
        check_out_obj = parse_iso_date(
            request.args.get("check_out"), fallback=check_in_obj + timedelta(days=1)
        )
        if check_out_obj is None or check_out_obj <= check_in_obj:
            check_out_obj = check_in_obj + timedelta(days=1)

        nights = (check_out_obj - check_in_obj).days
        results = search_hotels(city=city, category=category)

        return render_template(
            "hotels.html",
            hotels=results,
            city=city,
            category=category,
            check_in=check_in_obj.isoformat(),
            check_out=check_out_obj.isoformat(),
            nights=nights,
            max_rooms=app.config["MAX_HOTEL_ROOMS_PER_BOOKING"],
        )

    @app.route("/hotels/book", methods=["POST"])
    @login_required
    def book_hotel():
        hotel_id = request.form.get("hotel_id", "").strip()
        hotel = get_hotel_by_id(hotel_id)
        if not hotel:
            flash("Selected hotel was not found.", "danger")
            return redirect(url_for("hotels"))

        check_in_obj = parse_iso_date(request.form.get("check_in"), fallback=None)
        check_out_obj = parse_iso_date(request.form.get("check_out"), fallback=None)
        guest_name = request.form.get("guest_name", "").strip()
        guest_phone = request.form.get("guest_phone", "").strip()

        try:
            rooms = int(request.form.get("rooms", "1"))
            guests = int(request.form.get("guests", "2"))
        except ValueError:
            rooms, guests = 0, 0

        if check_in_obj is None or check_in_obj < date.today():
            flash("Please choose a valid check-in date (today or later).", "danger")
            return redirect(url_for("hotels", city=hotel["city"]))
        if check_out_obj is None or check_out_obj <= check_in_obj:
            flash("Check-out date must be after check-in date.", "danger")
            return redirect(url_for("hotels", city=hotel["city"]))
        if not (1 <= rooms <= min(app.config["MAX_HOTEL_ROOMS_PER_BOOKING"], hotel["available_rooms"])):
            flash("Please choose a valid number of rooms.", "danger")
            return redirect(url_for("hotels", city=hotel["city"]))
        if not (1 <= guests <= rooms * 4):
            flash("Number of guests exceeds room capacity (max 4 per room).", "danger")
            return redirect(url_for("hotels", city=hotel["city"]))
        if len(guest_name) < 2 or not PHONE_RE.match(guest_phone):
            flash("Please provide a valid primary guest name and phone number.", "danger")
            return redirect(url_for("hotels", city=hotel["city"]))

        nights = (check_out_obj - check_in_obj).days
        unit_price = int(hotel["price_per_night"])
        total_price = unit_price * nights * rooms

        booking_id = generate_booking_id("HTL")
        booking = {
            "booking_id": booking_id,
            "user_email": session["user_email"],
            "booking_type": "Hotel",
            "service_id": hotel["id"],
            "title": hotel["name"],
            "subtitle": f"{hotel['category']} Stay · {hotel['rating']}★",
            "source": hotel["city"],
            "destination": hotel["location"],
            "route_label": hotel["location"],
            "travel_date": check_in_obj.isoformat(),
            "check_out_date": check_out_obj.isoformat(),
            "nights": nights,
            "rooms": rooms,
            "passenger_count": guests,
            "travel_class": f"{hotel['category']} ({rooms} room{'s' if rooms > 1 else ''})",
            "passenger_name": guest_name,
            "passenger_phone": guest_phone,
            "unit_price": unit_price,
            "total_price": total_price,
            "status": "Confirmed",
        }

        try:
            db_service.create_booking(booking)
            notify = sns_service.send_booking_confirmation(
                session["user_email"], session["user_name"], booking
            )
            session[f"notify_{booking_id}"] = notify["detail"]
            flash(f"Hotel booking {booking_id} confirmed!", "success")
            return redirect(url_for("booking_summary", booking_id=booking_id))
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("hotels"))

    # ------------------------------------------------------------------
    # Booking Summary, My Bookings & Cancellation
    # ------------------------------------------------------------------
    @app.route("/booking/<booking_id>")
    @login_required
    def booking_summary(booking_id: str):
        try:
            booking = db_service.get_booking(session["user_email"], booking_id)
        except DataStoreError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("my_bookings"))

        if not booking:
            flash("Booking not found or you do not have access to view it.", "warning")
            return redirect(url_for("my_bookings"))

        notify_detail = session.pop(f"notify_{booking_id}", None)
        return render_template(
            "booking_summary.html",
            booking=booking,
            notify_detail=notify_detail,
        )

    @app.route("/my-bookings")
    @login_required
    def my_bookings():
        booking_type = request.args.get("type", "All").strip()
        try:
            all_bookings = db_service.get_user_bookings(session["user_email"])
            history = db_service.get_booking_history(session["user_email"])
        except DataStoreError as exc:
            flash(str(exc), "danger")
            all_bookings, history = [], []

        if booking_type in {"Bus", "Train", "Flight", "Hotel"}:
            filtered = [b for b in all_bookings if b.get("booking_type") == booking_type]
        else:
            booking_type = "All"
            filtered = all_bookings

        confirmed = [b for b in filtered if b.get("status") == "Confirmed"]
        cancelled = [b for b in filtered if b.get("status") == "Cancelled"]

        counts = {
            "all": len(all_bookings),
            "confirmed": sum(1 for b in all_bookings if b.get("status") == "Confirmed"),
            "cancelled": sum(1 for b in all_bookings if b.get("status") == "Cancelled"),
            "history": len(history),
        }

        return render_template(
            "my_bookings.html",
            bookings=filtered,
            confirmed_bookings=confirmed,
            cancelled_bookings=cancelled,
            history=history,
            counts=counts,
            active_type=booking_type,
        )

    @app.route("/booking/<booking_id>/cancel", methods=["POST"])
    @login_required
    def cancel_booking(booking_id: str):
        reason = request.form.get("reason", "").strip()
        redirect_to = request.form.get("redirect_to", "summary")

        try:
            updated = db_service.cancel_booking(session["user_email"], booking_id, reason=reason)
            notify = sns_service.send_booking_cancellation(
                session["user_email"], session["user_name"], updated, reason=reason
            )
            session[f"notify_{booking_id}"] = notify["detail"]
            flash(f"Booking {booking_id} has been cancelled.", "info")
        except ValueError as exc:
            flash(str(exc), "warning")
        except DataStoreError as exc:
            flash(str(exc), "danger")

        if redirect_to == "my_bookings":
            return redirect(url_for("my_bookings"))
        return redirect(url_for("booking_summary", booking_id=booking_id))

    # ------------------------------------------------------------------
    # Error handlers
    # ------------------------------------------------------------------
    @app.errorhandler(404)
    def page_not_found(_err):
        return (
            render_template(
                "error.html",
                code=404,
                title="Page Not Found",
                message="Sorry, the page or trip you are looking for does not exist.",
            ),
            404,
        )

    @app.errorhandler(500)
    def internal_error(_err):
        return (
            render_template(
                "error.html",
                code=500,
                title="Something Went Wrong",
                message="An unexpected error occurred. Please try again in a moment.",
            ),
            500,
        )

    return app


# Module-level WSGI app object for Gunicorn (`gunicorn app:app`)
app = create_app()

if __name__ == "__main__":
    app.run(host=app.config["HOST"], port=app.config["PORT"], debug=app.config["DEBUG"])
