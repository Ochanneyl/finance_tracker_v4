import csv
import io
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse

from flask import (Flask, Response, abort, flash, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# ---------------------------------------------------------------------------
# Configuration (set these as environment variables on your host)
#   SECRET_KEY     long random string  (REQUIRED in production)
#   DATABASE_PATH  path to the SQLite file, e.g. /data/finance.db (persistent disk)
#   COOKIE_SECURE  "1" when the site is served over HTTPS
#   APP_TIMEZONE   e.g. Asia/Jakarta, Asia/Makassar (default Asia/Jakarta)
#   FLASK_DEBUG    "1" only on your own computer
# ---------------------------------------------------------------------------
DB_NAME = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "finance.db"))
db_dir = os.path.dirname(DB_NAME)
if db_dir:
    os.makedirs(db_dir, exist_ok=True)


def _load_secret_key():
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    # Fallback so the app still runs: generate once and keep it next to the database.
    path = os.path.join(db_dir or BASE_DIR, ".secret_key")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(key)
    return key


app = Flask(__name__)
app.secret_key = _load_secret_key()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE", "0") == "1"
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # forms are tiny; reject big bodies

TZ_NAME = os.environ.get("APP_TIMEZONE", "Asia/Jakarta")
JENIS_VALID = {"pemasukan", "pengeluaran"}
MAX_NOMINAL = 1_000_000_000_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
NAMA_BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
              "Agustus", "September", "Oktober", "November", "Desember"]


def now():
    """Current time in the app's timezone (servers usually run in UTC)."""
    if ZoneInfo:
        try:
            return datetime.now(ZoneInfo(TZ_NAME))
        except Exception:
            pass
    return datetime.now()


def pick_month(value, sekarang):
    """Return (year, month) from 'YYYY-MM'; falls back to the current month
    when the value is missing, malformed, or in the future."""
    now_ym = (sekarang.year, sekarang.month)
    m = MONTH_RE.match(value or "")
    if not m:
        return now_ym
    ym = (int(m.group(1)), int(m.group(2)))
    return ym if ym <= now_ym else now_ym


def shift_month(ym, delta):
    idx = ym[0] * 12 + (ym[1] - 1) + delta
    return (idx // 12, idx % 12 + 1)


def fmt_month(ym):
    return f"{ym[0]:04d}-{ym[1]:02d}"


def csv_safe(value):
    """Stop spreadsheet apps from running a note like '=1+1' as a formula."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


# ---------------------------------------------------------------------------
# Security helpers: CSRF + headers
# ---------------------------------------------------------------------------
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def csrf_protect():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("_csrf", "")
        if not sent or not expected or not secrets.compare_digest(sent, expected):
            abort(400)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


@app.errorhandler(400)
def bad_request(e):
    return ("Sesi kedaluwarsa atau permintaan tidak valid. "
            "Muat ulang halaman lalu coba lagi. <a href='/'>Kembali</a>"), 400


# ---------------------------------------------------------------------------
# Input validation helpers
# ---------------------------------------------------------------------------
def parse_nominal(value, allow_zero=False):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if n < 0 or (n == 0 and not allow_zero) or n > MAX_NOMINAL:
        return None
    return n


def valid_date(value):
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def clean_transaction_form(form):
    """Return (data, error). data = (jenis, jumlah, kategori, catatan, tanggal)."""
    jenis = form.get("jenis", "")
    jumlah = parse_nominal(form.get("jumlah"))
    kategori = form.get("kategori", "").strip()
    catatan = form.get("catatan", "").strip()
    tanggal = form.get("tanggal", "")
    if jenis not in JENIS_VALID:
        return None, "Jenis transaksi tidak valid."
    if jumlah is None:
        return None, "Jumlah harus berupa angka lebih dari 0."
    if not kategori or len(kategori) > 50:
        return None, "Kategori wajib diisi (maksimal 50 karakter)."
    if len(catatan) > 200:
        return None, "Catatan maksimal 200 karakter."
    if not valid_date(tanggal):
        return None, "Tanggal tidak valid."
    return (jenis, jumlah, kategori, catatan, tanggal), None


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nama TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transaksi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            jenis TEXT NOT NULL,
            jumlah INTEGER NOT NULL,
            kategori TEXT NOT NULL,
            catatan TEXT,
            tanggal TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS budget (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kategori TEXT NOT NULL,
            batas_nominal INTEGER NOT NULL,
            UNIQUE(user_id, kategori),
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tabungan (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            nama_tujuan TEXT NOT NULL,
            target_nominal INTEGER NOT NULL,
            terkumpul INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)
    # Indexes: keep the dashboard fast as the data grows
    cur.execute("CREATE INDEX IF NOT EXISTS idx_transaksi_user_tgl ON transaksi (user_id, tanggal)")
    conn.commit()
    conn.close()


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated_function


@app.template_filter("rupiah")
def format_rupiah(angka):
    if angka is None:
        return "0"
    return f"{int(angka):,}".replace(",", ".")


# ---------------------------------------------------------------------------
# PWA files
# ---------------------------------------------------------------------------
@app.route("/manifest.json")
def manifest():
    resp = send_from_directory(app.root_path, "manifest.json", mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.root_path, "sw.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@app.route("/offline")
def offline():
    return render_template("offline.html")


# ---------------------------------------------------------------------------
# Login & register
# ---------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    mode = request.form.get("mode", "login") if request.method == "POST" else request.args.get("mode", "login")

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")  # not stripped: spaces may be intentional
        nama = request.form.get("nama", "").strip()

        conn = get_db()
        cur = conn.cursor()

        if mode == "register":
            if not nama or not username or not password:
                error = "Nama, username, dan password wajib diisi."
            elif len(nama) > 50:
                error = "Nama maksimal 50 karakter."
            elif not USERNAME_RE.match(username):
                error = "Username 3-30 karakter: huruf, angka, titik, garis bawah, atau strip."
            elif len(password) < 6:
                error = "Password minimal 6 karakter."
            else:
                hashed_pw = generate_password_hash(password)
                try:
                    cur.execute(
                        "INSERT INTO users (nama, username, password) VALUES (?, ?, ?)",
                        (nama, username, hashed_pw),
                    )
                    conn.commit()
                    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
                    session.clear()
                    session.permanent = True
                    session["user_id"] = user["id"]
                    session["nama_user"] = user["nama"]
                    conn.close()
                    return redirect(url_for("index"))
                except sqlite3.IntegrityError:
                    error = "Username sudah digunakan. Silakan pilih username lain."
        else:
            user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            if user and check_password_hash(user["password"], password):
                session.clear()
                session.permanent = True
                session["user_id"] = user["id"]
                session["nama_user"] = user["nama"]
                conn.close()
                return redirect(url_for("index"))
            else:
                error = "Username atau password salah."

        conn.close()

    return render_template("login.html", error=error, mode=mode)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# 1. Dashboard
# ---------------------------------------------------------------------------
@app.route("/")
@login_required
def index():
    user_id = session["user_id"]
    nama_user = session.get("nama_user", "Pengguna")

    conn = get_db()
    sekarang = now()
    ym = pick_month(request.args.get("bulan"), sekarang)
    is_current = ym == (sekarang.year, sekarang.month)
    bulan_prev = fmt_month(shift_month(ym, -1))
    bulan_next = None if is_current else fmt_month(shift_month(ym, 1))
    label_bulan = f"{NAMA_BULAN[ym[1] - 1]} {ym[0]}"
    bulan_like = f"{fmt_month(ym)}%"
    minggu_lalu = (sekarang - timedelta(days=7)).strftime("%Y-%m-%d")

    # One query for balance, month totals and weekly spending
    tot = conn.execute("""
        SELECT
          COALESCE(SUM(CASE WHEN jenis='pemasukan' THEN jumlah END), 0) AS masuk_all,
          COALESCE(SUM(CASE WHEN jenis='pengeluaran' THEN jumlah END), 0) AS keluar_all,
          COALESCE(SUM(CASE WHEN jenis='pemasukan' AND tanggal LIKE ? THEN jumlah END), 0) AS masuk_bulan,
          COALESCE(SUM(CASE WHEN jenis='pengeluaran' AND tanggal LIKE ? THEN jumlah END), 0) AS keluar_bulan,
          COALESCE(SUM(CASE WHEN jenis='pengeluaran' AND tanggal >= ? THEN jumlah END), 0) AS keluar_minggu
        FROM transaksi WHERE user_id = ?
    """, (bulan_like, bulan_like, minggu_lalu, user_id)).fetchone()

    saldo = tot["masuk_all"] - tot["keluar_all"]

    transaksi_terakhir = conn.execute(
        "SELECT * FROM transaksi WHERE user_id=? ORDER BY tanggal DESC, id DESC LIMIT 5",
        (user_id,),
    ).fetchall()

    # 7-day chart: one grouped query instead of 14
    hari7 = [sekarang - timedelta(days=i) for i in range(6, -1, -1)]
    rows = conn.execute("""
        SELECT tanggal, jenis, SUM(jumlah) AS total FROM transaksi
        WHERE user_id = ? AND tanggal >= ? GROUP BY tanggal, jenis
    """, (user_id, hari7[0].strftime("%Y-%m-%d"))).fetchall()
    per_hari = {(r["tanggal"], r["jenis"]): r["total"] for r in rows}

    nama_hari = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
    hari_labels, data_masuk_grafik, data_keluar_grafik = [], [], []
    for tgl in hari7:
        key = tgl.strftime("%Y-%m-%d")
        hari_labels.append(nama_hari[tgl.weekday()])
        data_masuk_grafik.append(per_hari.get((key, "pemasukan"), 0))
        data_keluar_grafik.append(per_hari.get((key, "pengeluaran"), 0))

    conn.close()
    return render_template(
        "index.html",
        nama_user=nama_user,
        saldo=saldo,
        masuk_bulan=tot["masuk_bulan"],
        keluar_bulan=tot["keluar_bulan"],
        keluar_minggu_ini=tot["keluar_minggu"],
        transaksi_terakhir=transaksi_terakhir,
        hari_labels=hari_labels,
        data_masuk_grafik=data_masuk_grafik,
        data_keluar_grafik=data_keluar_grafik,
        is_current=is_current,
        label_bulan=label_bulan,
        bulan_prev=bulan_prev,
        bulan_next=bulan_next,
    )


# ---------------------------------------------------------------------------
# 2. Add / edit / delete transactions
# ---------------------------------------------------------------------------
@app.route("/tambah", methods=["GET", "POST"])
@login_required
def tambah():
    user_id = session["user_id"]
    if request.method == "POST":
        data, error = clean_transaction_form(request.form)
        if error:
            flash(error)
            return redirect(url_for("tambah"))
        conn = get_db()
        conn.execute(
            "INSERT INTO transaksi (user_id, jenis, jumlah, kategori, catatan, tanggal) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, *data),
        )
        conn.commit()
        conn.close()
        flash("Transaksi berhasil disimpan.", "success")
        return redirect(url_for("index"))

    hari_ini = now().strftime("%Y-%m-%d")
    return render_template("tambah.html", hari_ini=hari_ini, nama_user=session.get("nama_user", "Pengguna"))


@app.route("/transaksi/edit/<int:id>", methods=["GET", "POST"])
@login_required
def edit_transaksi(id):
    user_id = session["user_id"]
    conn = get_db()

    transaksi_item = conn.execute(
        "SELECT * FROM transaksi WHERE id = ? AND user_id = ?", (id, user_id)
    ).fetchone()

    if not transaksi_item:
        conn.close()
        return redirect(url_for("riwayat"))

    if request.method == "POST":
        data, error = clean_transaction_form(request.form)
        if error:
            conn.close()
            flash(error)
            return redirect(url_for("edit_transaksi", id=id))
        conn.execute(
            """
            UPDATE transaksi
            SET jenis = ?, jumlah = ?, kategori = ?, catatan = ?, tanggal = ?
            WHERE id = ? AND user_id = ?
            """,
            (*data, id, user_id),
        )
        conn.commit()
        conn.close()
        flash("Perubahan berhasil disimpan.", "success")
        return redirect(url_for("riwayat"))

    conn.close()
    return render_template("edit_transaksi.html", t=transaksi_item, nama_user=session.get("nama_user", "Pengguna"))


def safe_back(default_endpoint):
    """Redirect back only to our own site (never to an outside URL)."""
    ref = request.referrer
    if ref and urlparse(ref).netloc == request.host:
        return redirect(ref)
    return redirect(url_for(default_endpoint))


@app.route("/transaksi/hapus/<int:id>", methods=["POST"])
@login_required
def hapus_transaksi(id):
    user_id = session["user_id"]
    conn = get_db()
    conn.execute("DELETE FROM transaksi WHERE id = ? AND user_id = ?", (id, user_id))
    conn.commit()
    conn.close()
    flash("Transaksi dihapus.", "success")
    return safe_back("riwayat")


# ---------------------------------------------------------------------------
# 3. Statistics & budget
# ---------------------------------------------------------------------------
@app.route("/budget", methods=["GET", "POST"])
@login_required
def budget():
    user_id = session["user_id"]
    conn = get_db()
    bulan_like = f"{now().strftime('%Y-%m')}%"

    if request.method == "POST":
        kategori = request.form.get("kategori", "").strip()
        batas = parse_nominal(request.form.get("batas_nominal"))
        if not kategori or len(kategori) > 50 or batas is None:
            conn.close()
            flash("Pilih kategori dan isi batas nominal dengan angka lebih dari 0.")
            return redirect(url_for("budget"))
        conn.execute("""
            INSERT INTO budget (user_id, kategori, batas_nominal) VALUES (?, ?, ?)
            ON CONFLICT(user_id, kategori) DO UPDATE SET batas_nominal = excluded.batas_nominal
        """, (user_id, kategori, batas))
        conn.commit()
        conn.close()
        flash("Budget berhasil disimpan.", "success")
        return redirect(url_for("budget"))

    pengeluaran_kategori = conn.execute("""
        SELECT kategori, SUM(jumlah) AS total
        FROM transaksi
        WHERE user_id=? AND jenis='pengeluaran' AND tanggal LIKE ?
        GROUP BY kategori
    """, (user_id, bulan_like)).fetchall()

    labels_kategori = [row["kategori"] for row in pengeluaran_kategori]
    values_kategori = [row["total"] for row in pengeluaran_kategori]
    total_pengeluaran_bulan = sum(values_kategori)
    terpakai_per_kategori = dict(zip(labels_kategori, values_kategori))

    data_budget = []
    for b in conn.execute("SELECT * FROM budget WHERE user_id=?", (user_id,)).fetchall():
        terpakai = terpakai_per_kategori.get(b["kategori"], 0)
        batas = b["batas_nominal"]
        persen = min(round(terpakai / batas * 100), 100) if batas > 0 else 0
        data_budget.append({
            "id": b["id"],
            "kategori": b["kategori"],
            "batas": batas,
            "terpakai": terpakai,
            "persen": persen,
            "lebih": max(terpakai - batas, 0),
        })

    conn.close()
    return render_template(
        "budget.html",
        data_budget=data_budget,
        labels_kategori=labels_kategori,
        values_kategori=values_kategori,
        total_pengeluaran_bulan=total_pengeluaran_bulan,
        nama_user=session.get("nama_user", "Pengguna"),
    )


# ---------------------------------------------------------------------------
# 4. Savings goals
# ---------------------------------------------------------------------------
@app.route("/tabungan", methods=["GET", "POST"])
@login_required
def tabungan():
    user_id = session["user_id"]
    conn = get_db()
    if request.method == "POST":
        aksi = request.form.get("aksi")
        if aksi == "buat":
            nama = request.form.get("nama_tujuan", "").strip()
            target = parse_nominal(request.form.get("target_nominal"))
            if not nama or len(nama) > 100 or target is None:
                flash("Isi nama tujuan dan target dengan angka lebih dari 0.")
            else:
                conn.execute(
                    "INSERT INTO tabungan (user_id, nama_tujuan, target_nominal, terkumpul) VALUES (?, ?, ?, 0)",
                    (user_id, nama, target),
                )
                flash("Tujuan tabungan dibuat.", "success")
        elif aksi == "tambah_saldo":
            tambah_uang = parse_nominal(request.form.get("nominal_tambah"))
            id_tab = request.form.get("id", type=int)
            if tambah_uang is None or id_tab is None:
                flash("Nominal menabung harus berupa angka lebih dari 0.")
            else:
                conn.execute(
                    "UPDATE tabungan SET terkumpul = terkumpul + ? WHERE id = ? AND user_id = ?",
                    (tambah_uang, id_tab, user_id),
                )
                flash("Tabungan bertambah.", "success")
        conn.commit()
        conn.close()
        return redirect(url_for("tabungan"))

    daftar_tabungan = conn.execute("SELECT * FROM tabungan WHERE user_id = ?", (user_id,)).fetchall()
    conn.close()
    return render_template("tabungan.html", daftar_tabungan=daftar_tabungan, nama_user=session.get("nama_user", "Pengguna"))


@app.route("/tabungan/hapus/<int:id>", methods=["POST"])
@login_required
def hapus_tabungan(id):
    user_id = session["user_id"]
    conn = get_db()
    conn.execute("DELETE FROM tabungan WHERE id = ? AND user_id = ?", (id, user_id))
    conn.commit()
    conn.close()
    flash("Tujuan tabungan dihapus.", "success")
    return redirect(url_for("tabungan"))


@app.route("/tabungan/edit/<int:id>", methods=["POST"])
@login_required
def edit_tabungan(id):
    user_id = session["user_id"]
    nama_tujuan = request.form.get("nama_tujuan", "").strip()
    target_nominal = parse_nominal(request.form.get("target_nominal"))
    terkumpul = parse_nominal(request.form.get("terkumpul"), allow_zero=True)

    if not nama_tujuan or len(nama_tujuan) > 100 or target_nominal is None or terkumpul is None:
        flash("Data tabungan tidak valid. Periksa nama, target, dan jumlah terkumpul.")
        return redirect(url_for("tabungan"))

    conn = get_db()
    conn.execute(
        "UPDATE tabungan SET nama_tujuan = ?, target_nominal = ?, terkumpul = ? WHERE id = ? AND user_id = ?",
        (nama_tujuan, target_nominal, terkumpul, id, user_id),
    )
    conn.commit()
    conn.close()
    flash("Tabungan diperbarui.", "success")
    return redirect(url_for("tabungan"))


# ---------------------------------------------------------------------------
# 6. Account: change password, theme, export
# ---------------------------------------------------------------------------
@app.route("/akun", methods=["GET", "POST"])
@login_required
def akun():
    user_id = session["user_id"]
    conn = get_db()
    user = conn.execute("SELECT nama, username, password FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:  # account no longer exists
        conn.close()
        session.clear()
        return redirect(url_for("login"))

    error = sukses = None
    if request.method == "POST":
        lama = request.form.get("password_lama", "")
        baru = request.form.get("password_baru", "")
        ulang = request.form.get("password_ulang", "")
        if not check_password_hash(user["password"], lama):
            error = "Password lama salah."
        elif len(baru) < 6:
            error = "Password baru minimal 6 karakter."
        elif baru != ulang:
            error = "Konfirmasi password baru tidak sama."
        elif baru == lama:
            error = "Password baru harus berbeda dari password lama."
        else:
            conn.execute("UPDATE users SET password = ? WHERE id = ?",
                         (generate_password_hash(baru), user_id))
            conn.commit()
            sukses = "Password berhasil diganti."
    conn.close()
    return render_template(
        "akun.html",
        user=user,
        error=error,
        sukses=sukses,
        bulan_maks=now().strftime("%Y-%m"),
        nama_user=session.get("nama_user", "Pengguna"),
    )


@app.route("/export.csv")
@login_required
def export_csv():
    user_id = session["user_id"]
    bulan = request.args.get("bulan", "")
    delimiter = ";" if request.args.get("pemisah") == "titikkoma" else ","

    query = "SELECT tanggal, jenis, kategori, jumlah, catatan FROM transaksi WHERE user_id = ?"
    params = [user_id]
    nama_file = "transaksi-semua.csv"
    if MONTH_RE.match(bulan):
        query += " AND tanggal LIKE ?"
        params.append(f"{bulan}%")
        nama_file = f"transaksi-{bulan}.csv"
    query += " ORDER BY tanggal, id"

    conn = get_db()
    rows = conn.execute(query, params).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(["Tanggal", "Jenis", "Kategori", "Jumlah (Rp)", "Catatan"])
    for r in rows:
        writer.writerow([r["tanggal"], r["jenis"], csv_safe(r["kategori"]), r["jumlah"], csv_safe(r["catatan"])])

    # BOM so Excel reads accents/emoji correctly
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{nama_file}"'},
    )


# ---------------------------------------------------------------------------
# 5. History & filters
# ---------------------------------------------------------------------------
@app.route("/riwayat")
@login_required
def riwayat():
    user_id = session["user_id"]
    conn = get_db()
    q = request.args.get("q", "")
    kategori = request.args.get("kategori", "")
    tanggal = request.args.get("tanggal", "")

    query = "SELECT * FROM transaksi WHERE user_id = ?"
    params = [user_id]

    if q:
        query += " AND (catatan LIKE ? OR kategori LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])
    if kategori:
        query += " AND kategori = ?"
        params.append(kategori)
    if tanggal:
        query += " AND tanggal = ?"
        params.append(tanggal)

    query += " ORDER BY tanggal DESC, id DESC LIMIT 500"
    semua_transaksi = conn.execute(query, params).fetchall()
    conn.close()

    return render_template(
        "riwayat.html",
        transaksi=semua_transaksi,
        q=q,
        kategori=kategori,
        tanggal=tanggal,
        nama_user=session.get("nama_user", "Pengguna"),
    )


init_db()

if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG") == "1"
    app.run(
        debug=debug,
        host="127.0.0.1" if debug else "0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
    )
