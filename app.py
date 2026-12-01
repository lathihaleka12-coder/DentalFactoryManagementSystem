
from flask import Flask, render_template, request, redirect, session, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import timedelta
import os
import secrets
import psycopg2
from psycopg2 import IntegrityError, Error
from openpyxl import Workbook
from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet


app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30)
)

DATABASE_URL = os.environ.get("DATABASE_URL")


# DATABASE CONNECTION

class Database:
    def __init__(self):
        if not DATABASE_URL:
            raise RuntimeError(
                "DATABASE_URL environment variable is missing."
            )

        self.connection = psycopg2.connect(
            DATABASE_URL,
            sslmode="require"
        )

    def execute(self, query, params=()):
        cursor = self.connection.cursor()
        query = query.replace("?", "%s")
        cursor.execute(query, params)
        return cursor

    def executemany(self, query, params):
        cursor = self.connection.cursor()
        query = query.replace("?", "%s")
        cursor.executemany(query, params)
        return cursor

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def get_db():
    return Database()


# DATABASE TABLE CREATION

def init_db():
    conn = get_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id BIGSERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS patients (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS dentists (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            specialization TEXT NOT NULL,
            phone TEXT NOT NULL,
            email TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id BIGSERIAL PRIMARY KEY,
            patient_name TEXT NOT NULL,
            dentist_name TEXT NOT NULL,
            job_type TEXT NOT NULL,
            order_date TEXT NOT NULL,
            due_date TEXT NOT NULL,
            status TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS productions (
            id BIGSERIAL PRIMARY KEY,
            job_id BIGINT NOT NULL,
            technician TEXT NOT NULL,
            stage TEXT NOT NULL,
            start_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending'
        )
    """)

    conn.execute("""
        ALTER TABLE productions
        ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'Pending'
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS bills (
            id BIGSERIAL PRIMARY KEY,
            job_id BIGINT NOT NULL,
            patient_name TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL,
            bill_date TEXT NOT NULL,
            payment_method TEXT NOT NULL,
            payment_status TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            setting_name TEXT PRIMARY KEY,
            setting_value TEXT
        )
    """)

    default_settings = [
        ("clinic_name", "Dental Factory"),
        ("phone", ""),
        ("email", ""),
        ("address", "")
    ]

    conn.executemany("""
        INSERT INTO settings (setting_name, setting_value)
        VALUES (?, ?)
        ON CONFLICT (setting_name) DO NOTHING
    """, default_settings)

    conn.commit()
    conn.close()


# LOGIN AUTHENTICATION

def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            return redirect("/login")
        return view(*args, **kwargs)

    return wrapped_view


@app.route("/setup-admin", methods=["GET", "POST"])
def setup_admin():
    conn = get_db()

    admin_exists = conn.execute(
        "SELECT id FROM users LIMIT 1"
    ).fetchone()

    conn.close()

    if admin_exists:
        return redirect("/login")

    error = None

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not username or not password:
            error = "Please enter a username and password."

        elif len(password) < 8:
            error = "Password must contain at least 8 characters."

        elif password != confirm_password:
            error = "Passwords do not match."

        else:
            conn = get_db()

            try:
                conn.execute(
                    """
                    INSERT INTO users (username, password_hash)
                    VALUES (?, ?)
                    """,
                    (username, generate_password_hash(password))
                )

                conn.commit()
                return redirect("/login")

            except IntegrityError:
                conn.connection.rollback()
                error = "That username already exists."

            finally:
                conn.close()

    return render_template("setup_admin.html", error=error)


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect("/")

    error = None

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        conn = get_db()

        user = conn.execute(
            """
            SELECT id, username, password_hash
            FROM users
            WHERE username = ?
            """,
            (username,)
        ).fetchone()

        conn.close()

        if user and check_password_hash(user[2], password):
            session.clear()
            session["user_id"] = user[0]
            session["username"] = user[1]
            session.permanent = True

            return redirect("/")

        error = "Invalid username or password."

    return render_template("login.html", error=error)


@app.route("/logout", methods=["GET"])
@login_required
def logout():
    session.clear()
    return redirect("/login")


# DASHBOARD

@app.route("/")
@login_required
def home():
    conn = get_db()

    total_patients = conn.execute(
        "SELECT COUNT(*) FROM patients"
    ).fetchone()[0]

    total_dentists = conn.execute(
        "SELECT COUNT(*) FROM dentists"
    ).fetchone()[0]

    pending_jobs = conn.execute("""
        SELECT COUNT(*) FROM jobs
        WHERE status = 'Pending'
    """).fetchone()[0]

    completed_jobs = conn.execute("""
        SELECT COUNT(*) FROM jobs
        WHERE status = 'Completed'
    """).fetchone()[0]

    todays_production = conn.execute("""
        SELECT COUNT(*) FROM productions
        WHERE start_date = CURRENT_DATE::text
    """).fetchone()[0]

    total_production = conn.execute(
        "SELECT COUNT(*) FROM productions"
    ).fetchone()[0]

    total_revenue = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM bills
        WHERE payment_status = 'Paid'
    """).fetchone()[0]

    pending_payment = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM bills
        WHERE payment_status = 'Pending'
    """).fetchone()[0]

    notifications = []

    overdue_jobs = conn.execute("""
        SELECT patient_name, job_type, due_date
        FROM jobs
        WHERE due_date < CURRENT_DATE::text
        AND status != 'Completed'
    """).fetchall()

    for job in overdue_jobs:
        notifications.append(
            f"Overdue Job: {job[0]} - {job[1]} (Due: {job[2]})"
        )

    pending_bills = conn.execute("""
        SELECT patient_name, amount
        FROM bills
        WHERE payment_status = 'Pending'
    """).fetchall()

    for bill in pending_bills:
        notifications.append(
            f"Pending Payment: {bill[0]} - INR {bill[1]:,.2f}"
        )

    recent_completed = conn.execute("""
        SELECT patient_name, job_type
        FROM jobs
        WHERE status = 'Completed'
        ORDER BY id DESC
        LIMIT 5
    """).fetchall()

    for job in recent_completed:
        notifications.append(
            f"Completed Job: {job[0]} - {job[1]}"
        )

    conn.close()

    return render_template(
        "index.html",
        total_patients=total_patients,
        total_dentists=total_dentists,
        pending_jobs=pending_jobs,
        completed_jobs=completed_jobs,
        todays_production=todays_production,
        total_production=total_production,
        total_revenue=total_revenue,
        pending_payment=pending_payment,
        notifications=notifications
    )


# PATIENT MANAGEMENT

@app.route("/patients", methods=["GET", "POST"])
@login_required
def patients():
    if request.method == "POST":
        name = request.form["name"].strip()
        phone = request.form["phone"].strip()
        address = request.form["address"].strip()

        if name and phone and address:
            conn = get_db()

            conn.execute(
                """
                INSERT INTO patients (name, phone, address)
                VALUES (?, ?, ?)
                """,
                (name, phone, address)
            )

            conn.commit()
            conn.close()

        return redirect("/patients")

    search_query = request.args.get("q", "").strip()
    conn = get_db()

    if search_query:
        patient_list = conn.execute("""
            SELECT * FROM patients
            WHERE name ILIKE ? OR phone ILIKE ?
            ORDER BY id DESC
        """, (
            f"%{search_query}%",
            f"%{search_query}%"
        )).fetchall()

    else:
        patient_list = conn.execute(
            "SELECT * FROM patients ORDER BY id DESC"
        ).fetchall()

    conn.close()

    return render_template(
        "patients.html",
        patients=patient_list,
        search_query=search_query
    )


@app.route("/edit_patient/<int:id>", methods=["GET", "POST"])
@login_required
def edit_patient(id):
    conn = get_db()

    if request.method == "POST":
        name = request.form["name"].strip()
        phone = request.form["phone"].strip()
        address = request.form["address"].strip()

        if name and phone and address:
            conn.execute(
                """
                UPDATE patients
                SET name=?, phone=?, address=?
                WHERE id=?
                """,
                (name, phone, address, id)
            )

            conn.commit()

        conn.close()
        return redirect("/patients")

    patient = conn.execute(
        "SELECT * FROM patients WHERE id=?",
        (id,)
    ).fetchone()

    conn.close()

    if patient is None:
        return redirect("/patients")

    return render_template("edit_patient.html", patient=patient)


@app.route("/delete_patient/<int:id>", methods=["POST"])
@login_required
def delete_patient(id):
    conn = get_db()

    conn.execute(
        "DELETE FROM patients WHERE id=?",
        (id,)
    )

    conn.commit()
    conn.close()

    return redirect("/patients")


# DENTIST MANAGEMENT

@app.route("/dentists", methods=["GET", "POST"])
@login_required
def dentists():
    if request.method == "POST":
        name = request.form["name"].strip()
        specialization = request.form["specialization"].strip()
        phone = request.form["phone"].strip()
        email = request.form["email"].strip()

        if name and specialization and phone and email:
            conn = get_db()

            conn.execute("""
                INSERT INTO dentists
                (name, specialization, phone, email)
                VALUES (?, ?, ?, ?)
            """, (name, specialization, phone, email))

            conn.commit()
            conn.close()

        return redirect("/dentists")

    search_query = request.args.get("q", "").strip()
    conn = get_db()

    if search_query:
        dentist_list = conn.execute("""
            SELECT * FROM dentists
            WHERE name ILIKE ?
            OR specialization ILIKE ?
            OR phone ILIKE ?
            ORDER BY id DESC
        """, (
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%"
        )).fetchall()

    else:
        dentist_list = conn.execute(
            "SELECT * FROM dentists ORDER BY id DESC"
        ).fetchall()

    conn.close()

    return render_template(
        "dentists.html",
        dentists=dentist_list,
        search_query=search_query
    )


@app.route("/edit_dentist/<int:id>", methods=["GET", "POST"])
@login_required
def edit_dentist(id):
    conn = get_db()

    if request.method == "POST":
        name = request.form["name"].strip()
        specialization = request.form["specialization"].strip()
        phone = request.form["phone"].strip()
        email = request.form["email"].strip()

        if name and specialization and phone and email:
            conn.execute("""
                UPDATE dentists
                SET name=?, specialization=?, phone=?, email=?
                WHERE id=?
            """, (name, specialization, phone, email, id))

            conn.commit()

        conn.close()
        return redirect("/dentists")

    dentist = conn.execute(
        "SELECT * FROM dentists WHERE id=?",
        (id,)
    ).fetchone()

    conn.close()

    if dentist is None:
        return redirect("/dentists")

    return render_template("edit_dentist.html", dentist=dentist)


@app.route("/delete_dentist/<int:id>", methods=["POST"])
@login_required
def delete_dentist(id):
    conn = get_db()

    conn.execute(
        "DELETE FROM dentists WHERE id=?",
        (id,)
    )

    conn.commit()
    conn.close()

    return redirect("/dentists")


# JOB TRACKING MANAGEMENT

@app.route("/job_tracking", methods=["GET", "POST"])
@login_required
def job_tracking():
    if request.method == "POST":
        patient_name = request.form["patient_name"].strip()
        dentist_name = request.form["dentist_name"].strip()
        job_type = request.form["job_type"].strip()
        order_date = request.form["order_date"].strip()
        due_date = request.form["due_date"].strip()
        status = request.form["status"].strip()

        if (
            patient_name and dentist_name and job_type
            and order_date and due_date and status
        ):
            conn = get_db()

            conn.execute("""
                INSERT INTO jobs
                (patient_name, dentist_name, job_type,
                 order_date, due_date, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                patient_name, dentist_name, job_type,
                order_date, due_date, status
            ))

            conn.commit()
            conn.close()

        return redirect("/job_tracking")

    search_query = request.args.get("q", "").strip()
    conn = get_db()

    if search_query:
        job_list = conn.execute("""
            SELECT * FROM jobs
            WHERE patient_name ILIKE ?
            OR dentist_name ILIKE ?
            OR job_type ILIKE ?
            OR status ILIKE ?
            ORDER BY id DESC
        """, (
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%"
        )).fetchall()

    else:
        job_list = conn.execute(
            "SELECT * FROM jobs ORDER BY id DESC"
        ).fetchall()

    conn.close()

    return render_template(
        "job_tracking.html",
        jobs=job_list,
        search_query=search_query
    )


@app.route("/edit_job/<int:id>", methods=["GET", "POST"])
@login_required
def edit_job(id):
    conn = get_db()

    if request.method == "POST":
        patient_name = request.form["patient_name"].strip()
        dentist_name = request.form["dentist_name"].strip()
        job_type = request.form["job_type"].strip()
        order_date = request.form["order_date"].strip()
        due_date = request.form["due_date"].strip()
        status = request.form["status"].strip()

        if (
            patient_name and dentist_name and job_type
            and order_date and due_date and status
        ):
            conn.execute("""
                UPDATE jobs
                SET patient_name=?, dentist_name=?, job_type=?,
                    order_date=?, due_date=?, status=?
                WHERE id=?
            """, (
                patient_name, dentist_name, job_type,
                order_date, due_date, status, id
            ))

            conn.commit()

        conn.close()
        return redirect("/job_tracking")

    job = conn.execute(
        "SELECT * FROM jobs WHERE id=?",
        (id,)
    ).fetchone()

    conn.close()

    if job is None:
        return redirect("/job_tracking")

    return render_template("edit_job.html", job=job)


@app.route("/delete_job/<int:id>", methods=["POST"])
@login_required
def delete_job(id):
    conn = get_db()

    conn.execute(
        "DELETE FROM jobs WHERE id=?",
        (id,)
    )

    conn.commit()
    conn.close()

    return redirect("/job_tracking")


# PRODUCTION MANAGEMENT

@app.route("/production", methods=["GET", "POST"])
@login_required
def production():
    if request.method == "POST":
        job_id = request.form["job_id"].strip()
        technician = request.form["technician"].strip()
        stage = request.form["stage"].strip()
        start_date = request.form["start_date"].strip()
        status = request.form["status"].strip()

        if (
            job_id.isdigit() and technician and stage
            and start_date
            and status in ["Pending", "In Progress", "Completed"]
        ):
            conn = get_db()

            conn.execute("""
                INSERT INTO productions
                (job_id, technician, stage, start_date, status)
                VALUES (?, ?, ?, ?, ?)
            """, (
                int(job_id), technician, stage,
                start_date, status
            ))

            conn.commit()
            conn.close()

        return redirect("/production")

    search_query = request.args.get("q", "").strip()
    conn = get_db()

    if search_query:
        production_list = conn.execute("""
            SELECT id, job_id, technician, stage, start_date, status
            FROM productions
            WHERE CAST(job_id AS TEXT) ILIKE ?
            OR technician ILIKE ?
            OR stage ILIKE ?
            OR status ILIKE ?
            ORDER BY id DESC
        """, (
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%"
        )).fetchall()

    else:
        production_list = conn.execute("""
            SELECT id, job_id, technician, stage, start_date, status
            FROM productions
            ORDER BY id DESC
        """).fetchall()

    conn.close()

    return render_template(
        "production.html",
        productions=production_list,
        search_query=search_query
    )


@app.route("/edit_production/<int:id>", methods=["GET", "POST"])
@login_required
def edit_production(id):
    conn = get_db()

    if request.method == "POST":
        job_id = request.form["job_id"].strip()
        technician = request.form["technician"].strip()
        stage = request.form["stage"].strip()
        start_date = request.form["start_date"].strip()
        status = request.form["status"].strip()

        if (
            job_id.isdigit() and technician and stage
            and start_date
            and status in ["Pending", "In Progress", "Completed"]
        ):
            conn.execute("""
                UPDATE productions
                SET job_id=?, technician=?, stage=?,
                    start_date=?, status=?
                WHERE id=?
            """, (
                int(job_id), technician, stage,
                start_date, status, id
            ))

            conn.commit()

        conn.close()
        return redirect("/production")

    production_item = conn.execute("""
        SELECT id, job_id, technician, stage, start_date, status
        FROM productions
        WHERE id=?
    """, (id,)).fetchone()

    conn.close()

    if production_item is None:
        return redirect("/production")

    return render_template(
        "edit_production.html",
        item=production_item
    )


@app.route("/delete_production/<int:id>", methods=["POST"])
@login_required
def delete_production(id):
    conn = get_db()

    conn.execute(
        "DELETE FROM productions WHERE id=?",
        (id,)
    )

    conn.commit()
    conn.close()

    return redirect("/production")


# BILLING - EXCEL EXPORT

@app.route("/export_billing")
@login_required
def export_billing():
    conn = get_db()

    bills = conn.execute("""
        SELECT id, job_id, patient_name, amount,
               bill_date, payment_method, payment_status
        FROM bills
        ORDER BY id DESC
    """).fetchall()

    conn.close()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Billing Records"

    sheet.append([
        "Bill ID",
        "Job ID",
        "Patient Name",
        "Amount",
        "Bill Date",
        "Payment Method",
        "Payment Status"
    ])

    for bill in bills:
        sheet.append(list(bill))

    for column in sheet.columns:
        max_length = max(
            len(str(cell.value or "")) for cell in column
        )

        sheet.column_dimensions[
            column[0].column_letter
        ].width = max_length + 4

    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    return send_file(
        buffer,
        as_attachment=True,
        download_name="Billing_Records.xlsx",
        mimetype=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )


# BILLING - PDF INVOICE

@app.route("/download_invoice/<int:id>")
@login_required
def download_invoice(id):
    conn = get_db()

    bill = conn.execute(
        "SELECT * FROM bills WHERE id=?",
        (id,)
    ).fetchone()

    settings_rows = conn.execute("""
        SELECT setting_name, setting_value
        FROM settings
    """).fetchall()

    settings_data = dict(settings_rows)

    conn.close()

    if not bill:
        return redirect("/billing")

    buffer = BytesIO()

    pdf = SimpleDocTemplate(
        buffer,
        pagesize=A4
    )

    styles = getSampleStyleSheet()
    content = []

    clinic_name = settings_data.get(
        "clinic_name", "Dental Clinic"
    )

    clinic_phone = settings_data.get("phone", "")
    clinic_email = settings_data.get("email", "")
    clinic_address = settings_data.get("address", "")

    content.append(
        Paragraph(clinic_name, styles["Title"])
    )

    content.append(Spacer(1, 15))

    content.append(
        Paragraph("DENTAL INVOICE", styles["Heading1"])
    )

    content.append(Spacer(1, 15))

    content.append(
        Paragraph(f"Invoice ID: {bill[0]}", styles["Normal"])
    )

    content.append(
        Paragraph(f"Job ID: {bill[1]}", styles["Normal"])
    )

    content.append(
        Paragraph(f"Patient Name: {bill[2]}", styles["Normal"])
    )

    content.append(
        Paragraph(
            f"Amount: INR {bill[3]:,.2f}",
            styles["Normal"]
        )
    )

    content.append(
        Paragraph(f"Bill Date: {bill[4]}", styles["Normal"])
    )

    content.append(
        Paragraph(
            f"Payment Method: {bill[5]}",
            styles["Normal"]
        )
    )

    content.append(
        Paragraph(
            f"Payment Status: {bill[6]}",
            styles["Normal"]
        )
    )

    content.append(Spacer(1, 25))

    content.append(
        Paragraph(f"Phone: {clinic_phone}", styles["Normal"])
    )

    content.append(
        Paragraph(f"Email: {clinic_email}", styles["Normal"])
    )

    content.append(
        Paragraph(f"Address: {clinic_address}", styles["Normal"])
    )

    content.append(Spacer(1, 25))

    content.append(
        Paragraph(
            "Thank you for your business!",
            styles["Italic"]
        )
    )

    pdf.build(content)
    buffer.seek(0)

    return send_file(
        buffer,
        as_attachment=True,
        download_name=f"Invoice_{bill[0]}.pdf",
        mimetype="application/pdf"
    )


# BILLING MANAGEMENT

@app.route("/billing", methods=["GET", "POST"])
@login_required
def billing():
    if request.method == "POST":
        job_id = request.form["job_id"].strip()
        patient_name = request.form["patient_name"].strip()
        amount = request.form["amount"].strip()
        bill_date = request.form["bill_date"].strip()
        payment_method = request.form["payment_method"].strip()
        payment_status = request.form["payment_status"].strip()

        try:
            amount = float(amount)
        except ValueError:
            amount = -1

        if (
            job_id.isdigit() and patient_name and amount >= 0
            and bill_date and payment_method and payment_status
        ):
            conn = get_db()

            conn.execute("""
                INSERT INTO bills
                (job_id, patient_name, amount, bill_date,
                 payment_method, payment_status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                int(job_id), patient_name, amount, bill_date,
                payment_method, payment_status
            ))

            conn.commit()
            conn.close()

        return redirect("/billing")

    search_query = request.args.get("q", "").strip()
    conn = get_db()

    if search_query:
        bill_list = conn.execute("""
            SELECT * FROM bills
            WHERE CAST(job_id AS TEXT) ILIKE ?
            OR patient_name ILIKE ?
            OR payment_method ILIKE ?
            OR payment_status ILIKE ?
            ORDER BY id DESC
        """, (
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%",
            f"%{search_query}%"
        )).fetchall()

    else:
        bill_list = conn.execute(
            "SELECT * FROM bills ORDER BY id DESC"
        ).fetchall()

    conn.close()

    return render_template(
        "billing.html",
        bills=bill_list,
        search_query=search_query
    )


@app.route("/edit_bill/<int:id>", methods=["GET", "POST"])
@login_required
def edit_bill(id):
    conn = get_db()

    if request.method == "POST":
        job_id = request.form["job_id"].strip()
        patient_name = request.form["patient_name"].strip()
        amount = request.form["amount"].strip()
        bill_date = request.form["bill_date"].strip()
        payment_method = request.form["payment_method"].strip()
        payment_status = request.form["payment_status"].strip()

        try:
            amount = float(amount)
        except ValueError:
            amount = -1

        if (
            job_id.isdigit() and patient_name and amount >= 0
            and bill_date and payment_method and payment_status
        ):
            conn.execute("""
                UPDATE bills
                SET job_id=?, patient_name=?, amount=?, bill_date=?,
                    payment_method=?, payment_status=?
                WHERE id=?
            """, (
                int(job_id), patient_name, amount, bill_date,
                payment_method, payment_status, id
            ))

            conn.commit()

        conn.close()
        return redirect("/billing")

    bill = conn.execute(
        "SELECT * FROM bills WHERE id=?",
        (id,)
    ).fetchone()

    conn.close()

    if bill is None:
        return redirect("/billing")

    return render_template("edit_bill.html", bill=bill)


@app.route("/delete_bill/<int:id>", methods=["POST"])
@login_required
def delete_bill(id):
    conn = get_db()

    conn.execute(
        "DELETE FROM bills WHERE id=?",
        (id,)
    )

    conn.commit()
    conn.close()

    return redirect("/billing")


# REPORTS

@app.route("/reports")
@login_required
def reports():
    conn = get_db()

    total_patients = conn.execute(
        "SELECT COUNT(*) FROM patients"
    ).fetchone()[0]

    total_dentists = conn.execute(
        "SELECT COUNT(*) FROM dentists"
    ).fetchone()[0]

    total_jobs = conn.execute(
        "SELECT COUNT(*) FROM jobs"
    ).fetchone()[0]

    total_productions = conn.execute(
        "SELECT COUNT(*) FROM productions"
    ).fetchone()[0]

    total_bills = conn.execute(
        "SELECT COUNT(*) FROM bills"
    ).fetchone()[0]

    total_revenue = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM bills
        WHERE payment_status='Paid'
    """).fetchone()[0]

    pending_amount = conn.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM bills
        WHERE payment_status='Pending'
    """).fetchone()[0]

    job_status = conn.execute("""
        SELECT status, COUNT(*)
        FROM jobs
        GROUP BY status
    """).fetchall()

    production_stages = conn.execute("""
        SELECT stage, COUNT(*)
        FROM productions
        GROUP BY stage
    """).fetchall()

    conn.close()

    return render_template(
        "reports.html",
        total_patients=total_patients,
        total_dentists=total_dentists,
        total_jobs=total_jobs,
        total_productions=total_productions,
        total_bills=total_bills,
        total_revenue=total_revenue,
        pending_amount=pending_amount,
        job_status=job_status,
        production_stages=production_stages
    )


# SETTINGS

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    conn = get_db()

    if request.method == "POST":
        clinic_name = request.form.get(
            "clinic_name", ""
        ).strip()

        phone = request.form.get(
            "phone", ""
        ).strip()

        email = request.form.get(
            "email", ""
        ).strip()

        address = request.form.get(
            "address", ""
        ).strip()

        settings_data = [
            ("clinic_name", clinic_name),
            ("phone", phone),
            ("email", email),
            ("address", address)
        ]

        try:
            conn.executemany("""
                INSERT INTO settings (setting_name, setting_value)
                VALUES (?, ?)
                ON CONFLICT (setting_name)
                DO UPDATE SET setting_value = EXCLUDED.setting_value
            """, settings_data)

            conn.commit()

        except Error as e:
            conn.connection.rollback()
            print("Settings Save Error:", e)

        finally:
            conn.close()

        return redirect("/settings?saved=1")

    settings_rows = conn.execute("""
        SELECT setting_name, setting_value
        FROM settings
    """).fetchall()

    conn.close()

    settings_data = dict(settings_rows)

    return render_template(
        "settings.html",
        settings=settings_data,
        saved=request.args.get("saved") == "1"
    )


# INITIALIZE DATABASE

init_db()


if __name__ == "__main__":
    app.run(debug=False)
