import os
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from db import init_db, get_or_create_user
from parser import parse_command, resolve_slack_mention
from commands import (
    handle_create,
    handle_trade,
    handle_settle_contract,
    handle_open_contracts,
    handle_dump,
    handle_poker,
    handle_buyin,
    handle_cashout,
    handle_settle_poker,
    handle_open_games,
    handle_mypnl,
    handle_aggpnl,
    handle_pay,
    handle_settle_up,
    handle_help,
    handle_correct_cashout,
)

COMMAND_MAP = {
    "create":           handle_create,
    "trade":            handle_trade,
    "settle_contract":  handle_settle_contract,
    "open_contracts":   handle_open_contracts,
    "dump":             handle_dump,
    "poker":            handle_poker,
    "buy-in":           handle_buyin,
    "cash-out":         handle_cashout,
    "settle_poker":     handle_settle_poker,
    "open_games":       handle_open_games,
    "mypnl":            handle_mypnl,
    "aggpnl":           handle_aggpnl,
    "pay":              handle_pay,
    "settle_up":        handle_settle_up,
    "help":             handle_help,
    "correct-cashout":  handle_correct_cashout,
}

load_dotenv()

app = App(token=os.environ["SLACK_BOT_TOKEN"])

BOT_USER_ID = "U0BB7EAHKNC"

def get_display_name(user_info):
    profile = user_info["user"].get("profile", {})
    return (
        profile.get("display_name")
        or profile.get("real_name")
        or user_info["user"].get("real_name")
        or user_info["user"].get("name")
        or "Unknown"
    )

@app.event("message")
def handle_message(event, say, client):
    try:
        text = event.get("text", "")
        if not text or event.get("bot_id"):
            return

        command, args = parse_command(text, BOT_USER_ID)
        if command is None:
            return

        sender_slack_id = event["user"]
        sender_info = client.users_info(user=sender_slack_id)
        sender_name = get_display_name(sender_info)
        sender = get_or_create_user(sender_slack_id, sender_name)

        handler = COMMAND_MAP.get(command)
        if handler:
            response = handler(args, sender, client)
        else:
            response = f"Unknown command `{command}`. Try `@quantbetbot help`."

        say(response)

    except Exception as e:
        print(f"ERROR: {e}")
        import traceback
        traceback.print_exc()
        say(f"Something went wrong: {e}")

if __name__ == "__main__":
    init_db()
    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    print("Bot is running...")
    handler.start()