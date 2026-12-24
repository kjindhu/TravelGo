# TravelGo — Cloud-Based Travel Booking Platform

**TravelGo** is a full-stack, responsive travel booking web application built with **Python Flask**, **Bootstrap 5**, **JavaScript**, **Jinja2**, and **AWS (`boto3`)**.

This is the project Demo link http://13.206.101.107:5000  (available only when server is running)

Users can register, log in, update their profile, search and book **Buses (with interactive seat selection)**, **Trains**, **Flights**, and **Hotels (Luxury & Budget)**, view booking summaries, inspect booking history, and cancel bookings.

The app works **immediately in local Demo Mode** before any AWS resources are created, and switches cleanly to **Amazon DynamoDB** and **Amazon SNS** via environment variables when deployed on **Amazon EC2** with an **IAM Role**.

---

## Project Structure

```text
TravelGo/
├── app.py                     # Flask application factory, routes, auth & validation
├── config.py                  # Environment-based configuration (no hardcoded keys)
├── requirements.txt           # Python dependencies
├── .env.example               # Template for environment variables
├── .gitignore                 # Excludes venv, .env, cache, and local_data/
├── README.md                  # Local setup, AWS integration & EC2 deployment guide
├── data/
│   ├── __init__.py
│   └── sample_data.py         # Static demo catalog data (routes, schedules, hotels)
├── services/
│   ├── __init__.py
│   ├── dynamodb_service.py    # DynamoDB repository + local JSON fallback store
│   └── sns_service.py         # Reusable Amazon SNS confirmation/cancellation emails
├── templates/
│   ├── base.html              # Navbar, TravelGo logo, flash alerts, footer
│   ├── index.html             # Homepage hero, tabbed search widget, featured stays
│   ├── login.html             # Login form
│   ├── register.html          # Registration form
│   ├── profile.html           # User profile, booking stats & cloud backend status
│   ├── buses.html             # Bus search & results
│   ├── seat_selection.html    # Interactive 32-seat bus layout & passenger form
│   ├── trains.html            # Train search, class breakdown & booking modal
│   ├── flights.html           # Flight search, cabin selection & booking modal
│   ├── hotels.html            # Hotel search, Luxury/Budget filter & booking modal
│   ├── booking_summary.html   # Ticket confirmation summary, print & cancel modal
│   ├── my_bookings.html       # All / Confirmed / Cancelled tabs & history timeline
│   └── error.html             # Friendly 404 / 500 error page
└── static/
    ├── css/style.css          # Modern responsive styling + print ticket rules
    └── js/script.js           # Route swap, seat selection, live fare calculators
```

---

## How Demo Data Is Separated from Real Bookings

- **Static Catalog Data (`data/sample_data.py`)**: Read-only sample buses, trains, flights, and hotels so every search flow works out of the box before connecting external travel supplier APIs.
- **User & Booking Data**:
  - When `USE_AWS=false` (**Demo Mode**): Saved to `local_data/travelgo_local_store.json` (gitignored). You can test registration, password hashing, login, seat locking, history, and cancellations immediately.
  - When `USE_AWS=true` (**AWS Live Mode**): Saved directly to **Amazon DynamoDB** (`TravelGo_Users`, `TravelGo_Bookings`, `TravelGo_BookingHistory`), and email alerts are published through **Amazon SNS**.

> **Security Note:** AWS access keys and secret keys are **never** hardcoded anywhere in this project. All `boto3` clients use the default AWS credential provider chain (EC2 IAM Role in production).

---

## 1. Local Setup (Before Creating AWS Resources)

### Prerequisites
- Python **3.10+** (tested with Flask 3.1)

### Windows (PowerShell)
```powershell
cd TravelGo
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

### macOS / Linux
```bash
cd TravelGo
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

Open your browser at **http://127.0.0.1:5000**.

### Quick End-to-End Local Test Checklist
1. Register a new account at `/register` and log in.
2. Search **Buses** (`Hyderabad` → `Bengaluru`), pick seats on the interactive map, and confirm.
3. Open **Buses** again for the same route and date — notice the booked seats are now disabled and seat count decreased.
4. Search and book a **Train**, **Flight**, and **Hotel** (test `Luxury` and `Budget` filters).
5. Open **My Bookings** → check **All**, **Confirmed**, **Cancelled**, and **History** tabs.
6. Open a booking summary and test **Print Ticket** and **Cancel Booking**.
7. Check `/api/health` to inspect active backend mode.

---

## 2. Connecting AWS Services Manually

When you are ready to switch from local JSON storage to AWS, follow these steps in the **AWS Management Console**.

### Step A — Create Amazon DynamoDB Tables

Create **3 tables** in your chosen AWS region (e.g., `ap-south-1` Mumbai or `us-east-1` N. Virginia). Select **On-demand** capacity mode for easy pay-per-request billing.

| Table Name | Partition Key (Type) | Sort Key (Type) | Purpose |
| :--- | :--- | :--- | :--- |
| `TravelGo_Users` | `email` (`String`) | *(none)* | Registered users, hashed passwords & profiles |
| `TravelGo_Bookings` | `user_email` (`String`) | `booking_id` (`String`) | Bus, Train, Flight & Hotel bookings |
| `TravelGo_BookingHistory` | `user_email` (`String`) | `event_key` (`String`) | Audit log (`BOOKED` / `CANCELLED` events) |

> **Production Scaling Tip:** For high-traffic bus seat availability lookups, add a Global Secondary Index (GSI) on `TravelGo_Bookings` keyed by `service_id` + `travel_date` so seat availability avoids scanning.

---

### Step B — Create an Amazon SNS Topic for Email Alerts

1. Open **Amazon SNS** → **Topics** → **Create topic**.
2. Choose **Standard**.
3. Name it `TravelGo-Notifications` and click **Create topic**.
4. Copy the **Topic ARN** (looks like `arn:aws:sns:ap-south-1:123456789012:TravelGo-Notifications`).
5. Click **Create subscription**:
   - **Protocol:** `Email`
   - **Endpoint:** your email address (you can also add test users' emails)
6. Open the confirmation email sent by AWS and click **Confirm subscription**.
7. *(Optional Filter Policy)* In production with multiple subscribed users, set a **Subscription filter policy** on `recipient_email` so each user only receives their own booking messages:
   ```json
   {
     "recipient_email": ["traveler@example.com"]
   }
   ```

---

### Step C — Create a Least-Privilege IAM Role for EC2

Never put `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` inside code or `.env` on EC2.

1. Open **IAM** → **Policies** → **Create policy** → **JSON** tab.
2. Paste this policy (replace `<REGION>`, `<ACCOUNT_ID>`, and table/topic names if changed):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "TravelGoDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:Query",
        "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/TravelGo_Users",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/TravelGo_Bookings",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/TravelGo_BookingHistory"
      ]
    },
    {
      "Sid": "TravelGoSNSPublish",
      "Effect": "Allow",
      "Action": [
        "sns:Publish"
      ],
      "Resource": "arn:aws:sns:<REGION>:<ACCOUNT_ID>:TravelGo-Notifications"
    }
  ]
}
```

3. Name the policy `TravelGoAppPolicy` and save it.
4. Go to **IAM** → **Roles** → **Create role**.
5. Select **AWS service** → **EC2** → **Next**.
6. Attach `TravelGoAppPolicy` → name the role `TravelGoEC2Role` → **Create role**.
7. Attach `TravelGoEC2Role` to your EC2 instance under **EC2 → Actions → Security → Modify IAM role**.

---

## 3. Production Deployment on Amazon EC2 (Linux)

### 1. Launch EC2 Instance
- **AMI:** Amazon Linux 2023 or Ubuntu 22.04/24.04 LTS
- **Instance Type:** `t2.micro` or `t3.small`
- **Security Group Inbound Rules:**
  - `SSH (22)` — Your IP only
  - `HTTP (80)` — `0.0.0.0/0`
  - `HTTPS (443)` — `0.0.0.0/0` *(recommended once you attach a domain + TLS)*
- Attach IAM Role: `TravelGoEC2Role`

### 2. Install System Packages & Clone App (Ubuntu Example)
```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip nginx git

cd /home/ubuntu
git clone <your-repo-url> TravelGo
cd TravelGo

python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

*(On Amazon Linux 2023, replace `apt` with `sudo dnf install -y python3 python3-pip nginx git`.)*

### 3. Configure Environment Variables (`.env`)
Generate a strong secret key:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Create `/home/ubuntu/TravelGo/.env`:
```ini
SECRET_KEY=<paste-generated-secret-key>
FLASK_DEBUG=false
SESSION_COOKIE_SECURE=false   # Set to true once HTTPS is enabled
HOST=127.0.0.1
PORT=8000

USE_AWS=true
AWS_REGION=ap-south-1

DYNAMODB_USERS_TABLE=TravelGo_Users
DYNAMODB_BOOKINGS_TABLE=TravelGo_Bookings
DYNAMODB_HISTORY_TABLE=TravelGo_BookingHistory

SNS_ENABLED=true
SNS_TOPIC_ARN=arn:aws:sns:ap-south-1:123456789012:TravelGo-Notifications
```

### 4. Verify Gunicorn Runs Cleanly
```bash
source /home/ubuntu/TravelGo/venv/bin/activate
gunicorn --workers 3 --bind 127.0.0.1:8000 app:app
```
Press `Ctrl+C` once confirmed.

### 5. Create a `systemd` Service
Create `/etc/systemd/system/travelgo.service`:
```ini
[Unit]
Description=TravelGo Flask Web Application (Gunicorn)
After=network.target

[Service]
User=ubuntu
Group=www-data
WorkingDirectory=/home/ubuntu/TravelGo
Environment="PATH=/home/ubuntu/TravelGo/venv/bin"
EnvironmentFile=/home/ubuntu/TravelGo/.env
ExecStart=/home/ubuntu/TravelGo/venv/bin/gunicorn --workers 3 --bind 127.0.0.1:8000 app:app
Restart=always

[Install]
WantedBy=multi-user.target
```

Enable and start the service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable travelgo
sudo systemctl start travelgo
sudo systemctl status travelgo
```

### 6. Configure Nginx Reverse Proxy
Create `/etc/nginx/sites-available/travelgo`:
```nginx
server {
    listen 80;
    server_name _;

    location /static/ {
        alias /home/ubuntu/TravelGo/static/;
        expires 7d;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Enable Nginx config and reload:
```bash
sudo ln -s /etc/nginx/sites-available/travelgo /etc/nginx/sites-enabled/travelgo
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx
```

Visit `http://<EC2_PUBLIC_IP>/` — TravelGo is now live on AWS!

Check `/api/health` (`http://<EC2_PUBLIC_IP>/api/health`) to confirm:
```json
{
  "app": "TravelGo",
  "sns": "Amazon SNS Live",
  "status": "ok",
  "storage": "AWS DynamoDB"
}
```

### 7. Updating Logs & Troubleshooting
```bash
# View live Gunicorn logs
sudo journalctl -u travelgo -f

# Restart after code or .env updates
sudo systemctl restart travelgo
```

---

## Security Features Included
- Password hashing via `werkzeug.security` (`generate_password_hash` / `check_password_hash`).
- Per-session CSRF token validation on all `POST` forms.
- Server-side price calculations (form submissions never dictate prices).
- Safe `next` redirect validation to prevent open redirects.
- HTTP-only, `SameSite=Lax` session cookies.
- Owner-scoped booking reads and cancellations (`user_email` partition key).
- Zero hardcoded AWS access keys or secret keys.
