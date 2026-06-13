import os
import json
import psycopg2
from db import get_conn, get_or_create_user
from parser import resolve_slack_mention


def handle_create(args, sender, client):
    if len(args) < 2:
        return "Usage: `@quantbetbot create, <contract_name>, <multiplier>`"

    name = args[0].strip()
    try:
        multiplier = float(args[1].strip())
    except ValueError:
        return "Multiplier must be a number."

    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO contracts (name, multiplier, created_by)
            VALUES (%s, %s, %s)
            RETURNING id
        """, (name, multiplier, sender["id"]))
        conn.commit()
        return f"Contract `{name}` created with multiplier `{multiplier}`."
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return f"A contract named `{name}` already exists."
    finally:
        cur.close()
        conn.close()


def handle_trade(args, sender, client):
    if len(args) < 5:
        return "Usage: `@quantbetbot trade, <contract_name>, <buyer>, <seller>, <qty>, <price>`"

    contract_name   = args[0].strip()
    buyer_slack_id  = resolve_slack_mention(args[1])
    seller_slack_id = resolve_slack_mention(args[2])

    try:
        qty = int(args[3].strip())
        if qty <= 0:
            return "Qty must be a positive integer."
    except ValueError:
        return "Qty must be a whole number (no decimals)."

    try:
        price = float(args[4].strip())
    except ValueError:
        return "Price must be a number."

    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM contracts WHERE name = %s", (contract_name,))
    contract = cur.fetchone()
    if not contract:
        cur.close(); conn.close()
        return f"No contract named `{contract_name}` found."
    if contract["status"] == "settled":
        cur.close(); conn.close()
        return f"Contract `{contract_name}` is already settled and cannot be traded."

    buyer_info  = client.users_info(user=buyer_slack_id)
    seller_info = client.users_info(user=seller_slack_id)
    buyer_name  = buyer_info["user"]["profile"].get("display_name") or buyer_info["user"]["profile"].get("real_name")
    seller_name = seller_info["user"]["profile"].get("display_name") or seller_info["user"]["profile"].get("real_name")
    buyer  = get_or_create_user(buyer_slack_id, buyer_name)
    seller = get_or_create_user(seller_slack_id, seller_name)

    notional = price * qty * float(contract["multiplier"])

    cur.execute("""
        INSERT INTO trades (contract_id, buyer_id, seller_id, qty, price, notional, logged_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """, (contract["id"], buyer["id"], seller["id"], qty, price, notional, sender["id"]))
    trade_id = cur.fetchone()["id"]
    conn.commit()
    cur.close()
    conn.close()

    return (
        f"Trade `#{trade_id}` logged.\n"
        f"> *Contract:* `{contract_name}` | *Multiplier:* `{contract['multiplier']}`\n"
        f"> *Buyer:* {buyer_name} | *Seller:* {seller_name}\n"
        f"> *Qty:* {qty} | *Price:* {price} | *Notional:* ${notional:,.2f}"
    )


def handle_settle_contract(args, sender, client):
    if len(args) < 2:
        return "Usage: `@quantbetbot settle_contract, <contract_name>, <settlement_price>`"

    contract_name = args[0].strip()
    try:
        settlement_price = float(args[1].strip())
    except ValueError:
        return "Settlement price must be a number."

    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM contracts WHERE name = %s", (contract_name,))
    contract = cur.fetchone()
    if not contract:
        cur.close(); conn.close()
        return f"No contract named `{contract_name}` found."
    if contract["status"] == "settled":
        cur.close(); conn.close()
        return f"Contract `{contract_name}` is already settled."

    cur.execute("""
        UPDATE contracts SET status = 'settled', settlement_price = %s WHERE name = %s
    """, (settlement_price, contract_name))
    conn.commit()
    cur.close()
    conn.close()

    return f"Contract `{contract_name}` settled at `{settlement_price}`. No further trading allowed."


def handle_open_contracts(args, sender, client):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT name, multiplier,
               (SELECT price FROM trades WHERE contract_id = contracts.id
                ORDER BY traded_at DESC LIMIT 1) AS last_price
        FROM contracts
        WHERE status = 'open'
        ORDER BY created_at DESC
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        return "No open contracts."

    lines = ["*Open contracts:*"]
    for r in rows:
        last = f"${r['last_price']}" if r["last_price"] else "no trades yet"
        lines.append(f"> `{r['name']}` | multiplier: `{r['multiplier']}` | last price: {last}")
    return "\n".join(lines)


def handle_dump(args, sender, client):
    if len(args) < 1:
        return "Usage: `@quantbetbot dump, <contract_name>`"

    contract_name = args[0].strip()
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM contracts WHERE name = %s", (contract_name,))
    contract = cur.fetchone()
    if not contract:
        cur.close(); conn.close()
        return f"No contract named `{contract_name}` found."

    cur.execute("""
        SELECT
            u.display_name,
            SUM(CASE WHEN t.buyer_id  = u.id THEN t.qty ELSE 0 END) -
            SUM(CASE WHEN t.seller_id = u.id THEN t.qty ELSE 0 END) AS net_position,
            (
                SUM(CASE WHEN t.buyer_id  = u.id THEN t.price * t.qty ELSE 0 END) -
                SUM(CASE WHEN t.seller_id = u.id THEN t.price * t.qty ELSE 0 END)
            ) / NULLIF(
                SUM(CASE WHEN t.buyer_id  = u.id THEN t.qty ELSE 0 END) -
                SUM(CASE WHEN t.seller_id = u.id THEN t.qty ELSE 0 END)
            , 0) AS avg_cost
        FROM trades t
        JOIN users u ON u.id = t.buyer_id OR u.id = t.seller_id
        WHERE t.contract_id = %s
        GROUP BY u.id, u.display_name
        HAVING (
            SUM(CASE WHEN t.buyer_id  = u.id THEN t.qty ELSE 0 END) -
            SUM(CASE WHEN t.seller_id = u.id THEN t.qty ELSE 0 END)
        ) != 0
        ORDER BY u.display_name
    """, (contract["id"],))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        return f"No open positions for `{contract_name}`."

    if contract["status"] == "open":
        lines = [f"*Positions for `{contract_name}`* (unsettled | multiplier: {contract['multiplier']}):"]
        lines.append("```{:<20} {:>10} {:>12}```".format("Player", "Net Pos", "Avg Cost"))
        for r in rows:
            avg = f"{float(r['avg_cost']):.4f}" if r["avg_cost"] else "N/A"
            lines.append("```{:<20} {:>10} {:>12}```".format(
                r["display_name"][:20], int(r["net_position"]), avg
            ))
    else:
        sp = float(contract["settlement_price"])
        lines = [f"*PnL for `{contract_name}`* (settled @ {sp} | multiplier: {contract['multiplier']}):"]
        lines.append("```{:<20} {:>10} {:>12} {:>12}```".format("Player", "Net Pos", "Avg Cost", "PnL"))
        for r in rows:
            if r["avg_cost"] is None:
                continue
            avg  = float(r["avg_cost"])
            net  = float(r["net_position"])
            mult = float(contract["multiplier"])
            pnl  = (sp - avg) * net * mult
            lines.append("```{:<20} {:>10} {:>12} {:>12}```".format(
                r["display_name"][:20], int(net), f"{avg:.4f}", f"${pnl:,.2f}"
            ))

    return "\n".join(lines)


def handle_poker(args, sender, client):
    if len(args) < 1:
        return "Usage: `@quantbetbot poker, <game_name>`"

    game_name = args[0].strip()
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO poker_games (name) VALUES (%s) RETURNING id", (game_name,))
        conn.commit()
        return f"Poker game `{game_name}` created. Players can now buy in."
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return f"A poker game named `{game_name}` already exists."
    finally:
        cur.close()
        conn.close()


def handle_buyin(args, sender, client):
    if len(args) < 3:
        return "Usage: `@quantbetbot buy-in, <game_name>, <player>, <amount>`"

    game_name       = args[0].strip()
    player_slack_id = resolve_slack_mention(args[1])
    try:
        amount = float(args[2].strip())
        if amount <= 0:
            return "Buy-in amount must be positive."
    except ValueError:
        return "Amount must be a number."

    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM poker_games WHERE name = %s", (game_name,))
    game = cur.fetchone()
    if not game:
        cur.close(); conn.close()
        return f"No poker game named `{game_name}` found."
    if game["status"] == "settled":
        cur.close(); conn.close()
        return f"Game `{game_name}` is already settled."

    player_info = client.users_info(user=player_slack_id)
    player_name = player_info["user"]["profile"].get("display_name") or player_info["user"]["profile"].get("real_name")
    player = get_or_create_user(player_slack_id, player_name)

    cur.execute("""
        INSERT INTO poker_entries (game_id, player_id, total_buyin)
        VALUES (%s, %s, %s)
        ON CONFLICT (game_id, player_id)
        DO UPDATE SET total_buyin = poker_entries.total_buyin + EXCLUDED.total_buyin
        RETURNING total_buyin
    """, (game["id"], player["id"], amount))
    entry = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()

    return f"{player_name} bought into `{game_name}` for `${amount:,.2f}`. Total buy-in: `${float(entry['total_buyin']):,.2f}`."


def handle_cashout(args, sender, client):
    if len(args) < 3:
        return "Usage: `@quantbetbot cash-out, <game_name>, <player>, <amount>`"

    game_name       = args[0].strip()
    player_slack_id = resolve_slack_mention(args[1])
    try:
        amount = float(args[2].strip())
        if amount < 0:
            return "Cash-out amount must be non-negative."
    except ValueError:
        return "Amount must be a number."

    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM poker_games WHERE name = %s", (game_name,))
    game = cur.fetchone()
    if not game:
        cur.close(); conn.close()
        return f"No poker game named `{game_name}` found."
    if game["status"] == "settled":
        cur.close(); conn.close()
        return f"Game `{game_name}` is already settled."

    player_info = client.users_info(user=player_slack_id)
    player_name = player_info["user"]["profile"].get("display_name") or player_info["user"]["profile"].get("real_name")
    player = get_or_create_user(player_slack_id, player_name)

    cur.execute("SELECT * FROM poker_entries WHERE game_id = %s AND player_id = %s", (game["id"], player["id"]))
    entry = cur.fetchone()
    if not entry:
        cur.close(); conn.close()
        return f"{player_name} has no buy-in recorded for `{game_name}`."
    if entry["cash_out"] is not None:
        cur.close(); conn.close()
        return f"{player_name} has already cashed out of `{game_name}`. Use `correct-cashout` to fix it (admin only)."

    cur.execute("""
        UPDATE poker_entries SET cash_out = %s WHERE game_id = %s AND player_id = %s
    """, (amount, game["id"], player["id"]))
    conn.commit()
    cur.close()
    conn.close()

    return f"{player_name} cashed out of `{game_name}` with `${amount:,.2f}`."


def handle_correct_cashout(args, sender, client):
    admin_ids = os.environ.get("ADMIN_USER_IDS", "").split(",")
    if sender["slack_user_id"] not in [a.strip() for a in admin_ids]:
        return "Only admins can correct cash-out entries."

    if len(args) < 3:
        return "Usage: `@quantbetbot correct-cashout, <game_name>, <player>, <amount>`"

    game_name       = args[0].strip()
    player_slack_id = resolve_slack_mention(args[1])
    try:
        amount = float(args[2].strip())
        if amount < 0:
            return "Cash-out amount must be non-negative."
    except ValueError:
        return "Amount must be a number."

    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM poker_games WHERE name = %s", (game_name,))
    game = cur.fetchone()
    if not game:
        cur.close(); conn.close()
        return f"No poker game named `{game_name}` found."
    if game["status"] == "settled":
        cur.close(); conn.close()
        return f"Game `{game_name}` is already settled and cannot be modified."

    player_info = client.users_info(user=player_slack_id)
    player_name = player_info["user"]["profile"].get("display_name") or player_info["user"]["profile"].get("real_name")
    player = get_or_create_user(player_slack_id, player_name)

    cur.execute("SELECT * FROM poker_entries WHERE game_id = %s AND player_id = %s", (game["id"], player["id"]))
    entry = cur.fetchone()
    if not entry:
        cur.close(); conn.close()
        return f"{player_name} has no entry in `{game_name}`."

    old = f"${float(entry['cash_out']):,.2f}" if entry["cash_out"] is not None else "none"
    cur.execute("""
        UPDATE poker_entries SET cash_out = %s WHERE game_id = %s AND player_id = %s
    """, (amount, game["id"], player["id"]))
    conn.commit()
    cur.close()
    conn.close()

    return f"Cash-out for {player_name} in `{game_name}` corrected: {old} -> `${amount:,.2f}`."


def handle_settle_poker(args, sender, client):
    if len(args) < 1:
        return "Usage: `@quantbetbot settle_poker, <game_name>`"

    game_name = args[0].strip()
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT * FROM poker_games WHERE name = %s", (game_name,))
    game = cur.fetchone()
    if not game:
        cur.close(); conn.close()
        return f"No poker game named `{game_name}` found."
    if game["status"] == "settled":
        cur.close(); conn.close()
        return f"Game `{game_name}` is already settled."

    cur.execute("""
        SELECT u.display_name, pe.total_buyin, pe.cash_out
        FROM poker_entries pe
        JOIN users u ON u.id = pe.player_id
        WHERE pe.game_id = %s
    """, (game["id"],))
    entries = cur.fetchall()

    if not entries:
        cur.close(); conn.close()
        return f"No players have bought into `{game_name}` yet."

    uncashed = [e["display_name"] for e in entries if e["cash_out"] is None]
    if uncashed:
        cur.close(); conn.close()
        return f"Can't settle — these players haven't cashed out yet: {', '.join(uncashed)}"

    total_buyin   = sum(float(e["total_buyin"]) for e in entries)
    total_cashout = sum(float(e["cash_out"]) for e in entries)

    if round(total_buyin, 2) != round(total_cashout, 2):
        cur.close(); conn.close()
        return (
            f"Can't settle — total buy-ins (`${total_buyin:,.2f}`) "
            f"!= total cash-outs (`${total_cashout:,.2f}`). "
            f"Difference: `${abs(total_buyin - total_cashout):,.2f}`. "
            f"Use `correct-cashout` to fix."
        )

    lines = [f"*Poker game `{game_name}` settled!*"]
    for e in entries:
        pnl  = float(e["cash_out"]) - float(e["total_buyin"])
        sign = "+" if pnl >= 0 else ""
        cur.execute("""
            UPDATE poker_entries SET pnl = %s
            WHERE game_id = %s AND player_id = (
                SELECT id FROM users WHERE display_name = %s
            )
        """, (pnl, game["id"], e["display_name"]))
        lines.append(
            f"> {e['display_name']}: buy-in `${float(e['total_buyin']):,.2f}` | "
            f"cash-out `${float(e['cash_out']):,.2f}` | PnL `{sign}${pnl:,.2f}`"
        )

    cur.execute("UPDATE poker_games SET status = 'settled', settled_at = NOW() WHERE id = %s", (game["id"],))
    conn.commit()
    cur.close()
    conn.close()

    return "\n".join(lines)


def handle_open_games(args, sender, client):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT pg.name, COUNT(pe.id) AS player_count, SUM(pe.total_buyin) AS total_buyin
        FROM poker_games pg
        LEFT JOIN poker_entries pe ON pe.game_id = pg.id
        WHERE pg.status = 'open'
        GROUP BY pg.id
        ORDER BY pg.created_at DESC
    """)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        return "No open poker games."

    lines = ["*Open poker games:*"]
    for r in rows:
        total = f"${float(r['total_buyin']):,.2f}" if r["total_buyin"] else "$0"
        lines.append(f"> `{r['name']}` | players: `{r['player_count']}` | total buy-in: {total}")
    return "\n".join(lines)


def handle_pay(args, sender, client):
    if len(args) < 3:
        return "Usage: `@quantbetbot pay, <sender>, <receiver>, <amount>`"

    from_slack_id = resolve_slack_mention(args[0])
    to_slack_id   = resolve_slack_mention(args[1])
    try:
        amount = float(args[2].strip())
        if amount <= 0:
            return "Amount must be positive."
    except ValueError:
        return "Amount must be a number."

    conn = get_conn()
    cur = conn.cursor()

    from_info = client.users_info(user=from_slack_id)
    to_info   = client.users_info(user=to_slack_id)
    from_name = from_info["user"]["profile"].get("display_name") or from_info["user"]["profile"].get("real_name")
    to_name   = to_info["user"]["profile"].get("display_name") or to_info["user"]["profile"].get("real_name")
    from_user = get_or_create_user(from_slack_id, from_name)
    to_user   = get_or_create_user(to_slack_id, to_name)

    cur.execute("""
        INSERT INTO payments (sender_id, receiver_id, amount)
        VALUES (%s, %s, %s)
    """, (from_user["id"], to_user["id"], amount))
    conn.commit()
    cur.close()
    conn.close()

    return f"Payment logged: {from_name} -> {to_name} `${amount:,.2f}`."


def _get_watermark(conn):
    cur = conn.cursor()
    cur.execute("SELECT MAX(settled_at) AS last FROM settle_up_log")
    row = cur.fetchone()
    cur.close()
    return row["last"] if row else None


def _get_pnl_for_user(user_id, conn, watermark):
    cur = conn.cursor()

    cur.execute("""
        SELECT
            c.settlement_price,
            c.multiplier,
            SUM(CASE WHEN t.buyer_id  = %s THEN t.qty ELSE 0 END) -
            SUM(CASE WHEN t.seller_id = %s THEN t.qty ELSE 0 END) AS net_pos,
            (
                SUM(CASE WHEN t.buyer_id  = %s THEN t.price * t.qty ELSE 0 END) -
                SUM(CASE WHEN t.seller_id = %s THEN t.price * t.qty ELSE 0 END)
            ) / NULLIF(
                SUM(CASE WHEN t.buyer_id  = %s THEN t.qty ELSE 0 END) -
                SUM(CASE WHEN t.seller_id = %s THEN t.qty ELSE 0 END)
            , 0) AS avg_cost
        FROM trades t
        JOIN contracts c ON c.id = t.contract_id
        WHERE (t.buyer_id = %s OR t.seller_id = %s)
          AND c.status = 'settled'
          AND (%s IS NULL OR t.traded_at > %s)
        GROUP BY c.id
    """, (user_id, user_id, user_id, user_id, user_id, user_id, user_id, user_id, watermark, watermark))
    contract_rows = cur.fetchall()

    contract_pnl = 0.0
    for r in contract_rows:
        if r["avg_cost"] is None or r["net_pos"] == 0:
            continue
        contract_pnl += (float(r["settlement_price"]) - float(r["avg_cost"])) * float(r["net_pos"]) * float(r["multiplier"])

    cur.execute("""
        SELECT COALESCE(SUM(pe.pnl), 0) AS poker_pnl
        FROM poker_entries pe
        JOIN poker_games pg ON pg.id = pe.game_id
        WHERE pe.player_id = %s
          AND pg.status = 'settled'
          AND (%s IS NULL OR pg.settled_at > %s)
    """, (user_id, watermark, watermark))
    poker_pnl = float(cur.fetchone()["poker_pnl"])

    cur.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN receiver_id = %s THEN amount ELSE 0 END), 0) -
            COALESCE(SUM(CASE WHEN sender_id   = %s THEN amount ELSE 0 END), 0) AS net_payments
        FROM payments
        WHERE (sender_id = %s OR receiver_id = %s)
          AND (%s IS NULL OR created_at > %s)
    """, (user_id, user_id, user_id, user_id, watermark, watermark))
    net_payments = float(cur.fetchone()["net_payments"])

    cur.close()
    return contract_pnl, poker_pnl, net_payments


def _user_has_activity(user_id, conn, watermark):
    cur = conn.cursor()
    cur.execute("""
        SELECT 1 FROM trades
        WHERE (buyer_id = %s OR seller_id = %s)
          AND (%s IS NULL OR traded_at > %s)
        LIMIT 1
    """, (user_id, user_id, watermark, watermark))
    if cur.fetchone():
        cur.close()
        return True

    cur.execute("""
        SELECT 1 FROM poker_entries pe
        JOIN poker_games pg ON pg.id = pe.game_id
        WHERE pe.player_id = %s
          AND pg.status = 'settled'
          AND (%s IS NULL OR pg.settled_at > %s)
        LIMIT 1
    """, (user_id, watermark, watermark))
    if cur.fetchone():
        cur.close()
        return True

    cur.execute("""
        SELECT 1 FROM payments
        WHERE (sender_id = %s OR receiver_id = %s)
          AND (%s IS NULL OR created_at > %s)
        LIMIT 1
    """, (user_id, user_id, watermark, watermark))
    if cur.fetchone():
        cur.close()
        return True

    cur.close()
    return False


def handle_mypnl(args, sender, client):
    conn = get_conn()
    watermark = _get_watermark(conn)
    contract_pnl, poker_pnl, net_payments = _get_pnl_for_user(sender["id"], conn, watermark)
    conn.close()

    grand_total = contract_pnl + poker_pnl + net_payments
    sign = lambda x: ("+" if x >= 0 else "") + f"${x:,.2f}"

    return (
        f"*Your PnL, {sender['display_name']}:*\n"
        f"> Contract PnL: `{sign(contract_pnl)}`\n"
        f"> Poker PnL:    `{sign(poker_pnl)}`\n"
        f"> Net payments: `{sign(net_payments)}`\n"
        f"> *Grand total: `{sign(grand_total)}`*"
    )


def handle_aggpnl(args, sender, client):
    conn = get_conn()
    watermark = _get_watermark(conn)
    cur = conn.cursor()
    cur.execute("SELECT id, display_name FROM users ORDER BY display_name")
    all_users = cur.fetchall()
    cur.close()

    if not all_users:
        conn.close()
        return "No users found."

    active = [(u["id"], u["display_name"]) for u in all_users if _user_has_activity(u["id"], conn, watermark)]
    conn_close = conn.close

    if not active:
        conn.close()
        return "No activity since last SETTLE_UP."

    rows = []
    for user_id, display_name in active:
        c_pnl, p_pnl, pay = _get_pnl_for_user(user_id, conn, watermark)
        total = c_pnl + p_pnl + pay
        rows.append((display_name, total))

    conn.close()

    rows.sort(key=lambda x: x[1], reverse=True)

    lines = ["*PnL leaderboard:*"]
    lines.append("```{:<20} {:>12}```".format("Player", "Total PnL"))
    for name, total in rows:
        sign = "+" if total >= 0 else ""
        lines.append("```{:<20} {:>12}```".format(name[:20], f"{sign}${total:,.2f}"))

    return "\n".join(lines)


def handle_settle_up(args, sender, client):
    admin_ids = os.environ.get("ADMIN_USER_IDS", "").split(",")
    if sender["slack_user_id"] not in [a.strip() for a in admin_ids]:
        return "You are not authorized to call `SETTLE_UP`."

    conn = get_conn()
    watermark = _get_watermark(conn)
    cur = conn.cursor()

    cur.execute("SELECT id, display_name FROM users")
    all_users = cur.fetchall()

    snapshot = {}
    for u in all_users:
        if not _user_has_activity(u["id"], conn, watermark):
            continue
        c_pnl, p_pnl, pay = _get_pnl_for_user(u["id"], conn, watermark)
        snapshot[u["display_name"]] = {
            "contract_pnl":  round(c_pnl, 2),
            "poker_pnl":     round(p_pnl, 2),
            "net_payments":  round(pay, 2),
            "grand_total":   round(c_pnl + p_pnl + pay, 2)
        }

    cur.execute("""
        INSERT INTO settle_up_log (triggered_by, snapshot_json)
        VALUES (%s, %s)
    """, (sender["id"], json.dumps(snapshot)))
    conn.commit()
    cur.close()
    conn.close()

    lines = [f"*SETTLE_UP called by {sender['display_name']}. All PnL reset to $0.*"]
    for name, data in sorted(snapshot.items(), key=lambda x: x[1]["grand_total"], reverse=True):
        sign = "+" if data["grand_total"] >= 0 else ""
        lines.append(f"> {name}: `{sign}${data['grand_total']:,.2f}`")
    return "\n".join(lines)


def handle_help(args, sender, client):
    return (
        "*Quant Bet Bot — commands:*\n"
        "```{:<20} {}```".format("Command", "Args") +
        "```{:<20} {}```".format("create", "contract_name, multiplier") +
        "```{:<20} {}```".format("trade", "contract_name, buyer, seller, qty, price") +
        "```{:<20} {}```".format("settle_contract", "contract_name, settlement_price") +
        "```{:<20} {}```".format("dump", "contract_name") +
        "```{:<20} {}```".format("open_contracts", "(no args)") +
        "```{:<20} {}```".format("poker", "game_name") +
        "```{:<20} {}```".format("buy-in", "game_name, player, amount") +
        "```{:<20} {}```".format("cash-out", "game_name, player, amount") +
        "```{:<20} {}```".format("correct-cashout", "game_name, player, amount  [admin]") +
        "```{:<20} {}```".format("settle_poker", "game_name") +
        "```{:<20} {}```".format("open_games", "(no args)") +
        "```{:<20} {}```".format("mypnl", "(no args)") +
        "```{:<20} {}```".format("aggpnl", "(no args)") +
        "```{:<20} {}```".format("pay", "sender, receiver, amount") +
        "```{:<20} {}```".format("SETTLE_UP", "(admin only)") +
        "```{:<20} {}```".format("help", "(no args)")
    )