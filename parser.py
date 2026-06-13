import re

def parse_command(text, bot_user_id):
    """
    Parses a message like '@BotName trade, CPI_2026, @Evan, @Jake, 5, 50.25'
    Returns (command, args_list) or (None, None) if not a bot command.
    """
    # Strip the bot mention from the start
    text = text.strip()
    mention_pattern = re.compile(rf"<@{bot_user_id}>", re.IGNORECASE)
    if not mention_pattern.match(text):
        return None, None

    # Remove the mention and clean up
    text = mention_pattern.sub("", text).strip()

    # Split on commas
    parts = [p.strip() for p in text.split(",")]
    if not parts or not parts[0]:
        return None, None

    command = parts[0].lower()
    args = parts[1:]

    return command, args

def resolve_slack_mention(arg):
    """
    Converts '<@U012AB3CD>' to 'U012AB3CD'.
    Returns arg unchanged if not a mention.
    """
    match = re.match(r"<@([A-Z0-9]+)>", arg.strip())
    if match:
        return match.group(1)
    return arg.strip()