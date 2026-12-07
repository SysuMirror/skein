"""Example forum connector.

An independent process: it polls a forum, submits triggers to the public API,
and posts signed ``thread.reply`` callbacks back to the original discussion.
It does not open the control-plane database.
"""

from .transform import already_delivered, callback_to_reply, post_to_trigger, status_note

__all__ = [
    "already_delivered",
    "callback_to_reply",
    "post_to_trigger",
    "status_note",
]
