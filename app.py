"""
CampusBite - Smart Canteen Ordering System
Run:
  py -m pip install -r requirements.txt
  py app.py

Demo admin:
  username: admin
  password: ChangeMe123!

Payment:
  Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET as environment variables.
  Razorpay Checkout supports payment methods enabled for your account.
  Never deploy with the demo admin password or default Flask secret.
"""
import os, sqlite3, json, secrets, string, hmac, hashlib
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, flash, render_template_string, jsonify, abort
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import razorpay
except ImportError:
    razorpay = None
try:
    import qrcode
    from io import BytesIO
    import base64
except ImportError:
    qrcode = None

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DATABASE_PATH", os.path.join(ROOT, "campusbite.db"))
app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-only-change-this-secret-before-deploying")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1")
KEY_ID = os.getenv("RAZORPAY_KEY_ID", "")
KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")
rzp = razorpay.Client(auth=(KEY_ID, KEY_SECRET)) if razorpay and KEY_ID and KEY_SECRET else None

STATUSES = ["Placed", "Confirmed", "Preparing", "Ready for Pickup", "Collected", "Cancelled"]

def connect():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def init_db():
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
          phone TEXT DEFAULT '', password TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS foods(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '',
          category TEXT DEFAULT 'Meals', price REAL NOT NULL, image TEXT DEFAULT '',
          available INTEGER DEFAULT 1, stock INTEGER DEFAULT 50, popular INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, code TEXT UNIQUE NOT NULL,
          token TEXT UNIQUE NOT NULL, items TEXT NOT NULL, subtotal REAL NOT NULL,
          discount REAL DEFAULT 0, total REAL NOT NULL, coupon TEXT DEFAULT '',
          pickup_time TEXT NOT NULL, status TEXT NOT NULL, payment_method TEXT NOT NULL,
          payment_status TEXT NOT NULL, razorpay_order_id TEXT DEFAULT '',
          payment_id TEXT DEFAULT '', created_at TEXT NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id));
        CREATE TABLE IF NOT EXISTS coupons(
          code TEXT PRIMARY KEY, percent INTEGER NOT NULL, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS reviews(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, food_id INTEGER,
          rating INTEGER NOT NULL, comment TEXT DEFAULT '', created_at TEXT NOT NULL);
        """)
        if c.execute("SELECT COUNT(*) FROM foods").fetchone()[0] == 0:
            foods = [
              ("Masala Dosa","Crispy dosa with potato masala and chutney","South Indian",75,"https://images.unsplash.com/photo-1668236543090-82eba5ee5976?w=800",1,60,1),
              ("Idli Vada","Soft idli, vada and sambar","South Indian",50,"https://images.unsplash.com/photo-1589301760014-d929f3979dbc?w=800",1,60,1),
              ("Veg Burger","Vegetable patty, lettuce and house sauce","Snacks",65,"https://images.unsplash.com/photo-1520072959219-c595dc870360?w=800",1,40,1),
              ("Paneer Roll","Paneer and vegetables wrapped fresh","Snacks",85,"https://images.unsplash.com/photo-1626700051175-6818013e1d4f?w=800",1,35,0),
              ("Veg Fried Rice","Wok-tossed rice with vegetables","Rice",90,"https://images.unsplash.com/photo-1603133872878-684f208fb84b?w=800",1,40,0),
              ("Lime Juice","Fresh lime cooler","Drinks",30,"https://images.unsplash.com/photo-1513558161293-cdaf765edfd47?w=800",1,80,0),
              ("Tea","Hot campus chai","Drinks",15,"https://images.unsplash.com/photo-1576092768241-dec231879fc3?w=800",1,100,0),
              ("Veg Sandwich","Toasted sandwich with fresh vegetables","Snacks",55,"https://images.unsplash.com/photo-1528735602780-2552fd46c7af?w=800",1,40,0)
            ]
            c.executemany("INSERT INTO foods(name,description,category,price,image,available,stock,popular) VALUES(?,?,?,?,?,?,?,?)", foods)
        c.execute("INSERT OR IGNORE INTO coupons VALUES('WELCOME10',10,1)")
        c.execute("INSERT OR IGNORE INTO coupons VALUES('CAMPUS5',5,1)")

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def rupees(n):
    return "₹{:,.2f}".format(float(n))

def make_qr(data):
    if not qrcode:
        return None
    im = qrcode.make(data)
    b = BytesIO()
    im.save(b, format="PNG")
    return base64.b64encode(b.getvalue()).decode()

def login_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not session.get("uid"):
            flash("Please log in first.", "warning")
            return redirect(url_for("login"))
        return fn(*a, **k)
    return w

def admin_required(fn):
    @wraps(fn)
    def w(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        return fn(*a, **k)
    return w

BASE = r"""
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ title }} | CampusBite</title><link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700;800&family=Outfit:wght@500;600;700;800&display=swap" rel="stylesheet">
<style>
:root{--g:#16845b;--d:#15372b;--m:#eaf7f0;--bg:#fbfaf6;--ink:#19231f;--muted:#718078;--line:#e6ece8;--gold:#ffb45e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:'DM Sans',sans-serif}a{text-decoration:none;color:inherit}
nav{height:70px;background:white;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 max(4%,calc((100% - 1200px)/2));position:sticky;top:0;z-index:10}
.brand{font:800 25px Outfit;color:var(--g)}.brand span{color:var(--d)}.links{display:flex;align-items:center;gap:17px;font-size:13px;font-weight:800}.wrap{max-width:1200px;margin:28px auto;padding:0 20px}
.btn,button{display:inline-block;border:0;border-radius:11px;background:var(--g);color:white;padding:11px 16px;font:800 14px 'DM Sans';cursor:pointer}.btn.light,button.light{background:var(--m);color:var(--g)}.btn.dark{background:var(--d)}button:disabled{opacity:.5}
.hero{background:linear-gradient(120deg,#143d2d,#19865d);border-radius:25px;color:white;padding:38px;display:flex;align-items:center;justify-content:space-between;overflow:hidden}.hero h1{font:800 clamp(32px,5vw,52px) Outfit;line-height:1.04;margin:10px 0}.hero p{max-width:550px;color:#d9f0e4;line-height:1.6}.emoji{font-size:85px;animation:float 3s ease-in-out infinite}@keyframes float{50%{transform:translateY(-12px) rotate(5deg)}}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(225px,1fr));gap:18px}.food,.panel{background:white;border:1px solid var(--line);border-radius:18px;overflow:hidden}.food{transition:.2s}.food:hover{transform:translateY(-4px);box-shadow:0 12px 28px #163b2a12}.food img{width:100%;height:155px;object-fit:cover;background:#eee}.foodbody{padding:15px}.food h3{font:700 19px Outfit;margin:7px 0}.food p{font-size:13px;color:var(--muted);min-height:34px}.foodfoot,.row{display:flex;justify-content:space-between;align-items:center;gap:12px}.price{font-weight:800;color:var(--d)}.panel{padding:22px;margin:18px 0}.section{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:28px 0 16px}.section h2,h1,h2{font-family:Outfit}.muted,.small{color:var(--muted)}.small{font-size:12px}.chip{display:inline-block;padding:9px 14px;border:1px solid var(--line);border-radius:25px;background:white;font-size:13px;font-weight:800;margin:3px}.chip.active{background:var(--m);color:var(--g)}
input,select,textarea{width:100%;padding:12px;border:1px solid #dce5df;border-radius:10px;background:white;font:inherit;margin:6px 0 14px}label{font-size:13px;font-weight:800}.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}.notice{padding:12px 15px;border-radius:12px;background:#fff5df;margin:12px 0}.success{background:#e8f8ee}.danger{background:#fff0ee}.status{display:inline-block;padding:6px 10px;border-radius:20px;background:var(--m);color:var(--g);font-size:12px;font-weight:800}.orderitem{display:flex;justify-content:space-between;gap:10px;border-bottom:1px solid var(--line);padding:11px 0}.qty{display:flex;align-items:center;gap:8px}.qty button{padding:5px 10px}.table{width:100%;border-collapse:collapse}.table th,.table td{text-align:left;padding:12px;border-bottom:1px solid var(--line);font-size:13px}.table-wrap{overflow-x:auto}.flash{padding:12px 15px;background:#fff5df;border-radius:10px;margin:10px 0}.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.stat{background:var(--m);padding:18px;border-radius:14px}.stat b{font:800 25px Outfit;display:block;color:var(--d)}footer{text-align:center;color:var(--muted);padding:38px 10px}
@media(max-width:700px){nav{padding:0 12px}.links{gap:9px;font-size:11px}.links .hide{display:none}.hero{padding:24px}.emoji{font-size:48px}.two{grid-template-columns:1fr}.table th,.table td{padding:8px}}
</style></head><body><nav><a class="brand" href="{{ url_for('home') }}">Campus<span>Bite</span> 🍽️</a><div class="links">
<a href="{{ url_for('home') }}">Menu</a>{% if session.get('uid') %}<a href="{{ url_for('my_orders') }}">My Orders</a><a class="hide" href="{{ url_for('profile') }}">Profile</a><a class="btn light" href="{{ url_for('cart') }}">Cart ({{ session.get('cart_count',0) }})</a><a href="{{ url_for('logout') }}">Logout</a>{% else %}<a href="{{ url_for('login') }}">Login</a><a class="btn" href="{{ url_for('register') }}">Sign up</a>{% endif %}<a class="hide" href="{{ url_for('admin_login') }}">Admin</a></div></nav>
<main class="wrap">{% with msgs=get_flashed_messages(with_categories=true) %}{% for cat,msg in msgs %}<div class="flash {{ 'success' if cat=='success' else '' }}">{{ msg }}</div>{% endfor %}{% endwith %}{{ body|safe }}</main><footer>CampusBite · Smart campus food ordering · Eat well, save time.</footer></body></html>
"""

def render_page(title, body, **ctx):
    return render_template_string(BASE, title=title, body=render_template_string(body, **ctx))

@app.context_processor
def inject_helpers():
    return {"money": rupees}

@app.before_request
def update_cart_count():
    session["cart_count"] = sum(session.get("cart", {}).values())

@app.route("/")
def home():
    q=request.args.get("q","").strip()
    cat=request.args.get("cat","All")
    with connect() as c:
        cats=["All"]+[r[0] for r in c.execute("SELECT DISTINCT category FROM foods ORDER BY category")]
        sql="SELECT * FROM foods WHERE available=1"; args=[]
        if cat!="All": sql+=" AND category=?"; args.append(cat)
        if q: sql+=" AND (name LIKE ? OR description LIKE ?)"; args += [f"%{q}%",f"%{q}%"]
        foods=c.execute(sql+" ORDER BY popular DESC,name",args).fetchall()
    body=r"""
    <section class="hero"><div><div class="small" style="color:#c6efda">SMART CAMPUS FOOD ORDERING</div><h1>Good food.<br>Zero queue.</h1><p>Explore the canteen menu, order ahead, pay online or at the counter, and collect when your meal is ready.</p><a class="btn" style="background:white;color:#176b4c" href="#menu">Explore menu ↓</a></div><div class="emoji">🍔🥤</div></section>
    <div class="section" id="menu"><h2>What are you craving?</h2><form method="get" style="max-width:350px"><input name="q" value="{{ q }}" placeholder="Search food..." style="margin:0"></form></div>
    <div>{% for x in cats %}<a class="chip {{ 'active' if x==cat else '' }}" href="{{ url_for('home',cat=x) }}">{{ x }}</a>{% endfor %}</div>
    <div class="grid" style="margin-top:18px">{% for f in foods %}<article class="food"><img src="{{ f.image or 'https://placehold.co/600x400?text=Food' }}" alt="{{ f.name }}"><div class="foodbody"><div class="small">{{ f.category }} {% if f.popular %} · ⭐ Popular{% endif %}</div><h3>{{ f.name }}</h3><p>{{ f.description }}</p><div class="foodfoot"><span class="price">{{ money(f.price) }}</span>{% if f.stock>0 %}<form method="post" action="{{ url_for('add_cart',fid=f.id) }}"><button>Add +</button></form>{% else %}<span class="small">Sold out</span>{% endif %}</div></div></article>{% else %}<p>No menu items found.</p>{% endfor %}</div>
    """
    return render_page("Menu",body,foods=foods,cats=cats,cat=cat,q=q)

@app.route("/register",methods=["GET","POST"])
def register():
    if request.method=="POST":
        name=request.form.get("name","").strip(); email=request.form.get("email","").strip().lower(); pw=request.form.get("password","")
        if not name or not email or len(pw)<8:
            flash("Enter your name, valid email and a password of at least 8 characters."); return redirect(url_for("register"))
        try:
            with connect() as c: c.execute("INSERT INTO users(name,email,phone,password,created_at) VALUES(?,?,?,?,?)",(name,email,request.form.get("phone",""),generate_password_hash(pw),now()))
            flash("Account created. Please log in.","success"); return redirect(url_for("login"))
        except sqlite3.IntegrityError: flash("Email already registered.")
    body=r"""<div class="panel" style="max-width:500px;margin:auto"><h1>Create account</h1><form method="post"><label>Full name</label><input name="name" required><label>Email</label><input name="email" type="email" required><label>Phone</label><input name="phone"><label>Password (minimum 8 characters)</label><input name="password" type="password" minlength="8" required><button>Create account</button></form><p>Already registered? <a href="{{ url_for('login') }}">Login</a></p></div>"""
    return render_page("Register",body)

@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        with connect() as c: u=c.execute("SELECT * FROM users WHERE email=?",(request.form.get("email","").lower().strip(),)).fetchone()
        if u and check_password_hash(u["password"],request.form.get("password","")):
            session.clear(); session["uid"]=u["id"]; session["name"]=u["name"]; return redirect(url_for("home"))
        flash("Incorrect email or password.")
    body=r"""<div class="panel" style="max-width:460px;margin:auto"><h1>Welcome back</h1><form method="post"><label>Email</label><input name="email" type="email" required><label>Password</label><input name="password" type="password" required><button>Login</button></form><p>New? <a href="{{ url_for('register') }}">Create account</a></p></div>"""
    return render_page("Login",body)

@app.route("/logout")
def logout():
    session.clear(); return redirect(url_for("home"))

@app.route("/profile")
@login_required
def profile():
    with connect() as c: u=c.execute("SELECT name,email,phone,created_at FROM users WHERE id=?",(session["uid"],)).fetchone()
    body=r"""<div class="panel" style="max-width:600px"><h1>My profile</h1><p><b>Name:</b> {{ u.name }}</p><p><b>Email:</b> {{ u.email }}</p><p><b>Phone:</b> {{ u.phone or 'Not added' }}</p><p><b>Joined:</b> {{ u.created_at }}</p></div>"""
    return render_page("Profile",body,u=u)

@app.post("/cart/add/<int:fid>")
@login_required
def add_cart(fid):
    with connect() as c: f=c.execute("SELECT * FROM foods WHERE id=? AND available=1",(fid,)).fetchone()
    if not f or f["stock"]<1: flash("This item is unavailable.")
    else:
        cart=session.get("cart",{}); k=str(fid); cart[k]=min(cart.get(k,0)+1,f["stock"]); session["cart"]=cart
        flash(f"{f['name']} added to cart.","success")
    return redirect(request.referrer or url_for("home"))

@app.route("/cart")
@login_required
def cart():
    cart=session.get("cart",{}); items=[]; subtotal=0
    with connect() as c:
        for fid,qty in cart.items():
            f=c.execute("SELECT * FROM foods WHERE id=?",(int(fid),)).fetchone()
            if f and f["available"]:
                item={"id":f["id"],"name":f["name"],"price":f["price"],"qty":qty}
                items.append(item); subtotal += f["price"]*qty
    body=r"""
    <h1>Your cart 🛒</h1>{% if items %}<div class="two"><section class="panel">{% for i in items %}<div class="orderitem"><div><b>{{ i.name }}</b><div class="small">{{ money(i.price) }} each</div></div><div class="qty"><form method="post" action="{{ url_for('change_cart',fid=i.id) }}"><input type="hidden" name="delta" value="-1"><button class="light">−</button></form><b>{{ i.qty }}</b><form method="post" action="{{ url_for('change_cart',fid=i.id) }}"><input type="hidden" name="delta" value="1"><button class="light">+</button></form></div><b>{{ money(i.price*i.qty) }}</b></div>{% endfor %}<p class="row"><b>Subtotal</b><b>{{ money(subtotal) }}</b></p><a class="btn light" href="{{ url_for('home') }}">Add more items</a></section>
    <section class="panel"><h2>Checkout</h2><form method="post" action="{{ url_for('checkout') }}"><label>Pickup date and time</label><input type="datetime-local" name="pickup" min="{{ min_pickup }}" required><label>Coupon</label><input name="coupon" placeholder="WELCOME10 or CAMPUS5"><label>Payment method</label><select name="method"><option value="razorpay">Pay online (UPI / QR / cards / netbanking where enabled)</option><option value="counter">Pay at canteen</option></select><p class="small">Online payment requires your Razorpay account keys in environment variables.</p><button style="width:100%">Place order · {{ money(subtotal) }}</button></form></section></div>{% else %}<div class="panel">Your cart is empty. <a href="{{ url_for('home') }}">Browse menu</a>.</div>{% endif %}
    """
    return render_page("Cart",body,items=items,subtotal=subtotal,min_pickup=(datetime.now()+timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M"))

@app.post("/cart/change/<int:fid>")
@login_required
def change_cart(fid):
    cart=session.get("cart",{}); k=str(fid); delta=int(request.form.get("delta",0)); new=cart.get(k,0)+delta
    if new<=0: cart.pop(k,None)
    else: cart[k]=new
    session["cart"]=cart
    return redirect(url_for("cart"))

def cart_snapshot():
    items=[]; subtotal=0
    with connect() as c:
        for fid,qty in session.get("cart",{}).items():
            f=c.execute("SELECT * FROM foods WHERE id=? AND available=1",(int(fid),)).fetchone()
            if not f or f["stock"]<qty: raise ValueError("One or more items are no longer available in the requested quantity.")
            items.append({"food_id":f["id"],"name":f["name"],"price":float(f["price"]),"qty":int(qty)})
            subtotal += f["price"]*qty
    if not items: raise ValueError("Your cart is empty.")
    return items,round(subtotal,2)

@app.post("/checkout")
@login_required
def checkout():
    try: items,subtotal=cart_snapshot()
    except ValueError as e: flash(str(e)); return redirect(url_for("cart"))
    pickup=request.form.get("pickup","")
    try:
        dt=datetime.strptime(pickup,"%Y-%m-%dT%H:%M")
        if dt < datetime.now()+timedelta(minutes=5): raise ValueError()
    except ValueError:
        flash("Choose a valid pickup time at least 5 minutes from now."); return redirect(url_for("cart"))
    method=request.form.get("method","counter")
    coupon=request.form.get("coupon","").strip().upper()
    discount=0
    with connect() as c:
        if coupon:
            cp=c.execute("SELECT * FROM coupons WHERE code=? AND active=1",(coupon,)).fetchone()
            if cp: discount=round(subtotal*cp["percent"]/100,2)
            else: flash("Coupon not valid; full price will be charged.")
        total=round(subtotal-discount,2)
        code="CB"+''.join(secrets.choice(string.digits) for _ in range(7))
        token=secrets.token_urlsafe(24)
        rp_order_id=""
        if method=="razorpay":
            if not rzp:
                flash("Online payment is not configured yet. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, or choose Pay at canteen.")
                return redirect(url_for("cart"))
            try:
                rp=rzp.order.create({"amount":int(round(total*100)),"currency":"INR","receipt":code,
                                     "notes":{"campusbite_order":code,"user_id":str(session["uid"])}})
                rp_order_id=rp["id"]
            except Exception as e:
                app.logger.exception("Razorpay order creation failed")
                flash("Payment gateway could not create an order. Check Razorpay keys and account settings.")
                return redirect(url_for("cart"))
        c.execute("""INSERT INTO orders(user_id,code,token,items,subtotal,discount,total,coupon,pickup_time,status,payment_method,payment_status,razorpay_order_id,created_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(session["uid"],code,token,json.dumps(items),subtotal,discount,total,coupon,dt.strftime("%Y-%m-%d %H:%M"),"Placed","Online" if method=="razorpay" else "At counter","Pending",rp_order_id,now()))
        oid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        for item in items:
            c.execute("UPDATE foods SET stock=stock-? WHERE id=?",(item["qty"],item["food_id"]))
    session.pop("cart",None)
    if method=="razorpay":
        return redirect(url_for("pay_order",oid=oid))
    flash("Order placed! Pay at the canteen counter.","success")
    return redirect(url_for("order_detail",oid=oid))

@app.route("/pay/<int:oid>")
@login_required
def pay_order(oid):
    with connect() as c: o=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,session["uid"])).fetchone()
    if not o: abort(404)
    if o["payment_status"]=="Paid": return redirect(url_for("order_detail",oid=oid))
    if not rzp or not o["razorpay_order_id"]: flash("Online payment is not configured."); return redirect(url_for("my_orders"))
    body=r"""
    <div class="panel" style="max-width:650px;margin:auto;text-align:center"><h1>Complete your payment</h1><p class="muted">Order {{ o.code }}</p><h2 style="font-size:36px;color:var(--g)">{{ money(o.total) }}</h2><p>Choose UPI (including QR if shown by your checkout), card or netbanking methods enabled on your Razorpay account.</p><button id="rzp-button" style="font-size:16px;padding:15px 25px">Pay securely now</button><p class="small">Do not close this page until payment is complete.</p></div>
    <script src="https://checkout.razorpay.com/v1/checkout.js"></script>
    <script>
    const options={key:{{ key|tojson }},amount:{{ amount }},currency:"INR",name:"CampusBite",description:"Food order {{ o.code }}",order_id:{{ rp_id|tojson }},
      prefill:{name:{{ name|tojson }},email:{{ email|tojson }},contact:{{ phone|tojson }}},
      theme:{color:"#16845b"},
      handler:function(response){
        const f=document.createElement('form');f.method='POST';f.action={{ verify_url|tojson }};
        for(const [k,v] of Object.entries(response)){const i=document.createElement('input');i.type='hidden';i.name=k;i.value=v;f.appendChild(i)}document.body.appendChild(f);f.submit();
      }};
    const checkout=new Razorpay(options);
    document.getElementById('rzp-button').onclick=function(e){checkout.open();e.preventDefault();};
    </script>
    """
    with connect() as c: u=c.execute("SELECT * FROM users WHERE id=?",(session["uid"],)).fetchone()
    return render_page("Payment",body,o=o,key=KEY_ID,amount=int(round(o["total"]*100)),rp_id=o["razorpay_order_id"],name=u["name"],email=u["email"],phone=u["phone"],verify_url=url_for("payment_verify",oid=oid))

@app.post("/payment/verify/<int:oid>")
@login_required
def payment_verify(oid):
    if not rzp: abort(503)
    pid=request.form.get("razorpay_payment_id",""); rid=request.form.get("razorpay_order_id",""); sig=request.form.get("razorpay_signature","")
    with connect() as c: o=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,session["uid"])).fetchone()
    if not o or rid!=o["razorpay_order_id"]: abort(400)
    try:
        rzp.utility.verify_payment_signature({"razorpay_order_id":rid,"razorpay_payment_id":pid,"razorpay_signature":sig})
        payment=rzp.payment.fetch(pid)
        if payment.get("status")!="captured":
            flash("Payment received but not yet captured. Please refresh or contact canteen staff.")
            return redirect(url_for("order_detail",oid=oid))
        with connect() as c: c.execute("UPDATE orders SET payment_status='Paid',payment_id=? WHERE id=?",(pid,oid))
        flash("Payment successful! Your order is confirmed.","success")
    except Exception:
        app.logger.exception("Payment signature verification failed")
        flash("Payment could not be verified. Do not pay again until you check the order status.")
    return redirect(url_for("order_detail",oid=oid))

@app.route("/payment/failed/<int:oid>")
@login_required
def payment_failed(oid):
    flash("Payment was not completed. You can retry from My Orders.")
    return redirect(url_for("my_orders"))

@app.route("/my-orders")
@login_required
def my_orders():
    with connect() as c: rows=c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC",(session["uid"],)).fetchall()
    orders=[]
    for r in rows:
        d=dict(r); d["items"]=json.loads(d["items"]); orders.append(d)
    body=r"""
    <h1>My Orders</h1><p class="muted">Your current and previous canteen orders.</p>{% for o in orders %}<section class="panel"><div class="row"><div><b>Order #{{ o.code }}</b><div class="small">{{ o.created_at }} · Pickup: {{ o.pickup_time }}</div></div><span class="status">{{ o.status }}</span></div>{% for i in o.items %}<div class="orderitem"><span>{{ i.name }} × {{ i.qty }}</span><b>{{ money(i.price*i.qty) }}</b></div>{% endfor %}<div class="row" style="margin-top:12px"><span><b>{{ money(o.total) }}</b> · {{ o.payment_status }}</span><a class="btn light" href="{{ url_for('order_detail',oid=o.id) }}">View details</a></div></section>{% else %}<div class="panel">No orders yet. <a href="{{ url_for('home') }}">Browse the menu</a>.</div>{% endfor %}
    """
    return render_page("My Orders",body,orders=orders)

@app.route("/order/<int:oid>")
@login_required
def order_detail(oid):
    with connect() as c: o=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,session["uid"])).fetchone()
    if not o: abort(404)
    items=json.loads(o["items"])
    qr=make_qr(url_for("pickup_verify",token=o["token"],_external=True))
    body=r"""
    <h1>Order #{{ o.code }}</h1><section class="panel"><div class="row"><b>Order status</b><span class="status">{{ o.status }}</span></div><p class="muted">Pickup time: {{ o.pickup_time }}</p>{% for i in items %}<div class="orderitem"><span>{{ i.name }} × {{ i.qty }}</span><b>{{ money(i.price*i.qty) }}</b></div>{% endfor %}<p class="row"><b>Total</b><b>{{ money(o.total) }}</b></p><p>Payment: <b>{{ o.payment_method }} · {{ o.payment_status }}</b></p>
    {% if o.payment_status!='Paid' and o.payment_method=='Online' %}<a class="btn" href="{{ url_for('pay_order',oid=o.id) }}">Retry online payment</a>{% endif %}
    {% if qr %}<div style="text-align:center;margin-top:20px"><h3>Pickup QR code</h3><img width="190" src="data:image/png;base64,{{ qr }}"><p class="small">Show this QR to canteen staff when collecting your food.</p></div>{% endif %}
    </section><a class="btn light" href="{{ url_for('my_orders') }}">Back to My Orders</a>
    """
    return render_page("Order details",body,o=o,items=items,qr=qr)

@app.route("/pickup/<token>")
@admin_required
def pickup_verify(token):
    with connect() as c: o=c.execute("SELECT orders.*,users.name FROM orders JOIN users ON users.id=orders.user_id WHERE token=?",(token,)).fetchone()
    if not o: abort(404)
    body=r"""<section class="panel"><h1>Pickup verification</h1><p>Order <b>{{ o.code }}</b> · {{ o.name }}</p><p>Status: <span class="status">{{ o.status }}</span></p><p>Payment: {{ o.payment_status }}</p>{% if o.status=='Ready for Pickup' %}<form method="post" action="{{ url_for('mark_collected',oid=o.id) }}"><button>Confirm collected</button></form>{% else %}<p class="small">Only orders marked Ready for Pickup can be collected.</p>{% endif %}</section>"""
    return render_page("Pickup verification",body,o=o)

@app.post("/admin/order/<int:oid>/collected")
@admin_required
def mark_collected(oid):
    with connect() as c: c.execute("UPDATE orders SET status='Collected' WHERE id=? AND status='Ready for Pickup'",(oid,))
    flash("Order marked collected.","success"); return redirect(url_for("admin_dashboard"))

@app.route("/review/<int:oid>",methods=["GET","POST"])
@login_required
def review(oid):
    with connect() as c: o=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,session["uid"])).fetchone()
    if not o: abort(404)
    if request.method=="POST":
        rating=max(1,min(5,int(request.form.get("rating",5))))
        with connect() as c: c.execute("INSERT INTO reviews(user_id,rating,comment,created_at) VALUES(?,?,?,?)",(session["uid"],rating,request.form.get("comment","")[:1000],now()))
        flash("Thank you for your feedback!","success"); return redirect(url_for("order_detail",oid=oid))
    body=r"""<div class="panel" style="max-width:550px"><h1>Rate your order</h1><form method="post"><label>Rating</label><select name="rating"><option>5</option><option>4</option><option>3</option><option>2</option><option>1</option></select><label>Comment</label><textarea name="comment" rows="4" placeholder="Tell us about your experience"></textarea><button>Submit feedback</button></form></div>"""
    return render_page("Feedback",body)

@app.route("/admin",methods=["GET","POST"])
def admin_login():
    if session.get("admin"): return redirect(url_for("admin_dashboard"))
    if request.method=="POST":
        user=request.form.get("username",""); pw=request.form.get("password","")
        if user==os.getenv("ADMIN_USERNAME","admin") and check_password_hash(generate_password_hash(os.getenv("ADMIN_PASSWORD","ChangeMe123!")),pw):
            session["admin"]=True; return redirect(url_for("admin_dashboard"))
        flash("Invalid admin login.")
    body=r"""<div class="panel" style="max-width:450px;margin:auto"><h1>Staff / Admin login</h1><form method="post"><label>Username</label><input name="username" required><label>Password</label><input name="password" type="password" required><button>Login</button></form><p class="small">Demo defaults: admin / ChangeMe123! Change these before deployment.</p></div>"""
    return render_page("Admin login",body)

@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    with connect() as c:
        total=c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        revenue=c.execute("SELECT COALESCE(SUM(total),0) FROM orders WHERE payment_status='Paid'").fetchone()[0]
        pending=c.execute("SELECT COUNT(*) FROM orders WHERE status IN ('Placed','Confirmed','Preparing')").fetchone()[0]
        users=c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        orders=c.execute("SELECT orders.*,users.name FROM orders JOIN users ON users.id=orders.user_id ORDER BY orders.id DESC LIMIT 100").fetchall()
        foods=c.execute("SELECT * FROM foods ORDER BY id DESC").fetchall()
        reviews=c.execute("SELECT reviews.*,users.name FROM reviews JOIN users ON users.id=reviews.user_id ORDER BY reviews.id DESC LIMIT 30").fetchall()
    body=r"""
    <div class="row"><h1>Admin dashboard</h1><a class="btn light" href="{{ url_for('admin_logout') }}">Logout staff</a></div>
    <div class="stats"><div class="stat"><span class="small">Total orders</span><b>{{ total }}</b></div><div class="stat"><span class="small">Paid revenue</span><b>{{ money(revenue) }}</b></div><div class="stat"><span class="small">Active orders</span><b>{{ pending }}</b></div><div class="stat"><span class="small">Students</span><b>{{ users }}</b></div></div>
    <section class="panel"><h2>Manage orders</h2><div class="table-wrap"><table class="table"><tr><th>Order</th><th>Student</th><th>Total</th><th>Payment</th><th>Status</th><th>Update</th></tr>{% for o in orders %}<tr><td>{{ o.code }}<div class="small">{{ o.created_at }}</div></td><td>{{ o.name }}</td><td>{{ money(o.total) }}</td><td>{{ o.payment_status }}</td><td>{{ o.status }}</td><td><form method="post" action="{{ url_for('update_order',oid=o.id) }}"><select name="status">{% for s in statuses %}<option {{ 'selected' if s==o.status else '' }}>{{ s }}</option>{% endfor %}</select><button>Save</button></form></td></tr>{% endfor %}</table></div></section>
    <div class="two"><section class="panel"><h2>Add food item</h2><form method="post" action="{{ url_for('add_food') }}"><label>Food name</label><input name="name" required><label>Description</label><input name="description"><label>Category</label><input name="category" value="Meals"><label>Price (₹)</label><input name="price" type="number" step=".01" min="1" required><label>Image URL</label><input name="image"><label>Stock quantity</label><input name="stock" type="number" value="50"><button>Add to menu</button></form></section>
    <section class="panel"><h2>Menu & stock</h2>{% for f in foods %}<div class="orderitem"><div><b>{{ f.name }}</b><div class="small">{{ money(f.price) }} · stock {{ f.stock }}</div></div><form method="post" action="{{ url_for('food_toggle',fid=f.id) }}"><button class="light">{{ 'Hide' if f.available else 'Show' }}</button></form></div>{% endfor %}</section></div>
    <section class="panel"><h2>Student feedback</h2>{% for r in reviews %}<p><b>{{ r.name }}</b> · {{ '⭐'*r.rating }}<br>{{ r.comment }}</p><hr>{% else %}<p class="muted">No feedback yet.</p>{% endfor %}</section>
    """
    return render_page("Admin dashboard",body,total=total,revenue=revenue,pending=pending,users=users,orders=orders,foods=foods,reviews=reviews,statuses=STATUSES)

@app.post("/admin/order/<int:oid>/status")
@admin_required
def update_order(oid):
    status=request.form.get("status")
    if status not in STATUSES: abort(400)
    with connect() as c:
        o=c.execute("SELECT payment_status FROM orders WHERE id=?",(oid,)).fetchone()
        if not o: abort(404)
        if status in ("Preparing","Ready for Pickup","Collected") and o["payment_status"]!="Paid":
            flash("Mark payment as paid before moving this order to preparation/pickup.")
        else:
            c.execute("UPDATE orders SET status=? WHERE id=?",(status,oid)); flash("Order status updated.","success")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/food/add")
@admin_required
def add_food():
    try:
        with connect() as c:
            c.execute("INSERT INTO foods(name,description,category,price,image,stock) VALUES(?,?,?,?,?,?)",
                      (request.form["name"],request.form.get("description",""),request.form.get("category","Meals"),float(request.form["price"]),request.form.get("image",""),max(0,int(request.form.get("stock",50)))))
        flash("Food item added.","success")
    except Exception: flash("Could not add item. Check the price and details.")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/food/<int:fid>/toggle")
@admin_required
def food_toggle(fid):
    with connect() as c: c.execute("UPDATE foods SET available=CASE available WHEN 1 THEN 0 ELSE 1 END WHERE id=?",(fid,))
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/logout")
def admin_logout():
    session.pop("admin",None); return redirect(url_for("home"))

@app.errorhandler(404)
def not_found(e): return render_page("Not found","<div class='panel'><h1>Page not found</h1><a href='/'>Return home</a></div>"),404

if __name__=="__main__":
    init_db()
    import webbrowser, threading
    port=int(os.getenv("PORT","5000"))
    threading.Timer(1.2,lambda:webbrowser.open(f"http://127.0.0.1:{port}")).start()
    print("\\nCampusBite running at http://127.0.0.1:%s"%port)
    print("Admin demo login: admin / ChangeMe123! (change before deployment)")
    print("Razorpay configured:", bool(rzp))
    app.run(host="127.0.0.1",port=port,debug=False)