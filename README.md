# Stocker — Cloud-based stock trading simulator

A responsive Flask learning project for an AWS Cloud Practitioner demonstration. It simulates a stock-trading experience using virtual cash. It is **not** connected to NSE/BSE, a broker, a payment gateway, or a live market-data provider. No real securities are bought or sold.

## Features
- Registration, login and logout
- Werkzeug password hashing (passwords are never stored in plain text)
- Market watch with search and simulated prices
- Simulated buy/sell orders using ₹1,00,000 virtual starting cash
- Portfolio valuation and order history
- Mobile-friendly interface; each page uses internal CSS and inline JavaScript
- Local SQLite mode for easy development
- Optional DynamoDB persistence and SNS notifications
- Designed to run on an AWS EC2 instance using an IAM instance role

## Project structure

```text
stocker_cloud_trading/
├── app.py
├── requirements.txt
├── .env.example
├── README.md
└── templates/
    ├── landing.html
    ├── register.html
    ├── login.html
    ├── dashboard.html
    ├── market.html
    ├── trade.html
    ├── portfolio.html
    ├── orders.html
    ├── 404.html
    └── 500.html
```

## 1. Run locally (SQLite mode)

Python 3.10+ is recommended.

### Windows PowerShell

```powershell
cd path\to\stocker_cloud_trading
py -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set `SECRET_KEY` to a long random value. Keep `DYNAMODB_ENABLED=false` for the first run.

```powershell
python app.py
```

Open `http://127.0.0.1:5000`.

If PowerShell blocks activation, run this once for the current terminal:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\venv\Scripts\Activate.ps1
```

### Linux / macOS

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

## 2. AWS architecture

- **EC2:** Hosts the Flask application. Use Gunicorn behind Nginx for a deployment; do not use Flask's development server in production.
- **DynamoDB:** Stores users, stock reference data, portfolio positions and orders when `DYNAMODB_ENABLED=true`.
- **IAM:** Attach an EC2 instance profile role with only the required DynamoDB table actions and SNS publish permission. Do not put access keys in source code or commit them.
- **SNS:** Sends welcome and order notification messages when `SNS_TOPIC_ARN` is configured. Subscribe an email to the SNS topic and confirm the subscription.

### DynamoDB tables to create

Create all tables in the same AWS region set in `AWS_REGION` (default `ap-south-1`):

| Table | Partition key | Sort key |
|---|---|---|
| `StockerUsers` | `email` (String) | — |
| `StockerStocks` | `symbol` (String) | — |
| `StockerPortfolio` | `user_email` (String) | `symbol` (String) |
| `StockerOrders` | `order_id` (String) | — |

The code currently uses `scan` plus a filter for per-user portfolio and order retrieval. This is suitable only for a small classroom demo. For a production workload, add a `user_email` GSI to `StockerOrders` and use `Query`, and consider pagination and transactional writes.

### Minimum IAM permissions for the EC2 role

Replace the region, account ID and table names with your values. Scope resources to the four table ARNs and the SNS topic ARN.

- `dynamodb:GetItem`
- `dynamodb:PutItem`
- `dynamodb:UpdateItem`
- `dynamodb:DeleteItem`
- `dynamodb:Scan`
- `sns:Publish`

Do not use broad `AdministratorAccess` for the application role. The EC2 role should be attached through an instance profile.

### Enable AWS mode

1. Create the four DynamoDB tables above.
2. Create an SNS topic (Standard) and subscribe/confirm your email.
3. Create and attach a least-privilege IAM role to the EC2 instance.
4. Copy `.env.example` to `.env` on the EC2 instance and set:
   ```dotenv
   DYNAMODB_ENABLED=true
   AWS_REGION=ap-south-1
   SNS_TOPIC_ARN=arn:aws:sns:ap-south-1:YOUR_ACCOUNT_ID:YOUR_TOPIC
   ```
5. Ensure the EC2 instance role has access to the tables and topic.
6. Install dependencies and start the app. On startup, the app inserts the starter stock records if they are not already present.

## 3. EC2 deployment outline

1. Launch an Amazon Linux 2023 or Ubuntu EC2 instance.
2. Configure the security group to allow SSH from your IP and HTTP/HTTPS from intended users. Avoid exposing port 5000 publicly.
3. Attach the IAM instance profile described above.
4. Copy the project to the instance (for example using SCP or Git).
5. Install Python, create a virtual environment, and run `pip install -r requirements.txt`.
6. Configure `.env` with a strong `SECRET_KEY`, AWS mode and SNS topic.
7. Run behind Gunicorn and Nginx. Example test command:
   ```bash
   gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
   ```
8. Configure Nginx as a reverse proxy and enable TLS with a trusted certificate.
9. Set `COOKIE_SECURE=true` only when HTTPS is configured.
10. Use systemd to keep Gunicorn running after reboot.

## Security and production notes
- Passwords are hashed using Werkzeug's secure password hashing utilities.
- Set a strong, unique `SECRET_KEY`; never use the development fallback in deployment.
- Use HTTPS, secure cookies, rate limiting, CSRF protection, input validation and monitoring before exposing this application publicly.
- This is an educational prototype, not a production brokerage platform. It does not implement real-time quotes, exchange connectivity, KYC, regulatory controls, settlement, or real-money payments.
- Demo cash and stock prices are simulated. The displayed daily percentage changes are illustrative sample data.

## Troubleshooting
- `ModuleNotFoundError`: activate your virtual environment and run `pip install -r requirements.txt`.
- `Address already in use`: change `PORT` in `.env` or stop the other process.
- AWS `AccessDenied`: verify the EC2 instance profile policy, region, table names and SNS topic ARN.
- DynamoDB `ResourceNotFoundException`: create the tables exactly as shown before setting `DYNAMODB_ENABLED=true`.
- If you change from local mode to AWS mode, local SQLite users and orders are not copied automatically. They are separate storage backends.
