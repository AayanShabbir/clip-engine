"""Veto-mode approval: ✅/❌ reactions on the approval channel.

A clip is auto-approved (queued to Buffer) 45 minutes after posting UNLESS the
owner reacts ❌ first. Pure logic is testable; Discord HTTP only in check().
"""
import urllib.parse

API = "https://discord.com/api/v10"


def veto_decision(icons, now, deadline, bot_id):
    """icons: {'cross': [user dicts], 'check': [user dicts]}.
    Returns 'drop' | 'queue' | 'wait'."""
    humans = lambda users: [u for u in (users or [])
                            if str(u.get("id")) != str(bot_id)]
    if humans(icons.get("cross")):
        return "drop"
    if humans(icons.get("check")):
        return "queue"          # owner fast-tracked with ✅
    if now >= deadline:
        return "queue"
    return "wait"


def fetch_icons(msg_id, channel, token, bot_id, http_get):
    """http_get(url, token) -> list of reaction user dicts (injectable for tests)."""
    out = {}
    for key, emoji in (("cross", "❌"), ("check", "✅")):
        url = (f"{API}/channels/{channel}/messages/{msg_id}/reactions/"
               f"{urllib.parse.quote(emoji)}?limit=50")
        out[key] = http_get(url, token)
    return out
