import os
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()

def get_conn():
    return psycopg2.connect(os.environ["DATABASE_URL"], cursor_factory=RealDictCursor)

def init_db():
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            slack_user_id TEXT UNIQUE NOT NULL,
            display_name TEXT,
            is_admin BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS contracts (
            id SERIAL PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            multiplier NUMERIC NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            settlement_price NUMERIC,
            created_by INTEGER REFERENCES users(id),
            created_at TIMESTAMPTZ DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS trades (
            id SERIAL PRIMARY KEY,
            contract_id INTEGER REFERENCES contracts(id),
            buyer_id INTEGER REFERENCES users(id),
            seller_id INTEGER REFERENCES users(id),
            qty INTEGER NOT NULL,
            price NUMERIC NOT NULL,
            notional NUMERIC NOT NULL,
            logged_by INTEGER REFERENCES users(id),
            traded_at TIMESTAMPTZ DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS payments (
            id SERIAL PRIMARY KEY,
            sender_id INTEGER REFERENCES users(id),
            receiver_id INTEGER REFERENCES users(id),
            amount NUMERIC NOT NULL,
            note TEXT,
            settled_up_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS poker_games (
            id SERIAL PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TIMESTAMPTZ DEFAULT NOW(),
            settled_at TIMESTAMPTZ
        );

        CREATE TABLE IF NOT EXISTS poker_entries (
            id SERIAL PRIMARY KEY,
            game_id INTEGER REFERENCES poker_games(id),
            player_id INTEGER REFERENCES users(id),
            total_buyin NUMERIC NOT NULL DEFAULT 0,
            cash_out NUMERIC,
            pnl NUMERIC,
            UNIQUE(game_id, player_id)
        );

        CREATE TABLE IF NOT EXISTS settle_up_log (
            id SERIAL PRIMARY KEY,
            triggered_by INTEGER REFERENCES users(id),
            snapshot_json JSONB,
            settled_at TIMESTAMPTZ DEFAULT NOW()
        );
    """)

    conn.commit()
    cur.close()
    conn.close()
    print("DB initialized.")

def get_or_create_user(slack_user_id, display_name=None):
    admin_ids = os.environ.get("ADMIN_USER_IDS", "").split(",")
    is_admin = slack_user_id.strip() in [a.strip() for a in admin_ids]

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO users (slack_user_id, display_name, is_admin)
        VALUES (%s, %s, %s)
        ON CONFLICT (slack_user_id) DO UPDATE
            SET display_name = EXCLUDED.display_name
        RETURNING *
    """, (slack_user_id, display_name, is_admin))
    user = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    return user

if __name__ == "__main__":
    init_db()