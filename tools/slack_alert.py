# Pika — Slack Alert Tool
# Sends messages to any Pika channel

import os
from pathlib import Path
import re
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from dotenv import load_dotenv

load_dotenv()

client = WebClient(token=os.getenv("SLACK_BOT_TOKEN"))

def send_to_slack(channel, message):
    try:
        response = client.chat_postMessage(
            channel=channel,
            text=message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"),
            link_names=False, unfurl_links=False, unfurl_media=False
        )
        warnings = response.get("response_metadata", {}).get("warnings", [])
        if not response.get("ok") or "message_truncated" in warnings:
            print("⚠️ Slack did not confirm the full report")
            return False
        print(f"✅ Pika sent message to {channel}")
        return True
    except SlackApiError as e:
        print(f"❌ Slack error: {e.response['error']}")
        return False
    except Exception as e:
        print(f"❌ Slack unexpected error: {type(e).__name__}")
        return False


def send_document_to_slack(channel_id, path, introduction):
    """Upload and share the guide with its introduction in the same API operation."""
    if not re.fullmatch(r'[CG][A-Z0-9]{8,}', channel_id or ''):
        print('⚠️ SLACK_PROJECTS_CHANNEL_ID is missing or invalid — using file fallback')
        return False
    try:
        path = Path(path)
        # Escape model-derived title text so it cannot introduce Slack markup mentions.
        comment = introduction.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        response = client.files_upload_v2(
            channel=channel_id, file=str(path), filename=path.name,
            title='Pika weekly project guide', initial_comment=comment,
        )
        confirmed = bool(response.get('ok') and any(
            item.get('id') for item in response.get('files', [])
        ))
        print('✅ Word guide shared to Slack' if confirmed else
              '⚠️ Slack did not confirm the guide file — using file fallback')
        return confirmed
    except SlackApiError as error:
        code = error.response.get('error')
        known = {'missing_scope', 'not_in_channel', 'channel_not_found', 'invalid_auth',
                 'not_authed', 'token_revoked', 'ratelimited', 'file_uploads_disabled',
                 'account_inactive', 'invalid_arguments'}
        print(f"⚠️ Slack file delivery failed: {code if code in known else 'upload_failed'}")
        return False
    except Exception:
        print('⚠️ Slack file delivery failed — using file fallback')
        return False

# Test function
if __name__ == "__main__":
    send_to_slack(
        "#pika-internships",
        "⚡ *Pika is online!*\nI am Pika, your weekly reporting assistant.\nI am now connected to Slack and ready to work for you!\n— Pika ⚡"
    )
