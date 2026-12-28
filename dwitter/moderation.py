"""
Deleting content, with a record when it is a moderator who deletes it.

Every view that lets a user delete a dweet or a comment calls the functions here,
after it has checked that the user may. When the user is not the author, it is a
moderator action and a ModeratorAction is stored.

The record is written in the same transaction as the deletion. If it cannot be
written, nothing is deleted and the request fails with an error, which is reported
like any other server error: a moderator action without a record does not happen.
An author deleting their own content writes no record and cannot be affected.
"""
from threading import Thread

from django.db import transaction

from dwitter.models import ModeratorAction
from dwitter.webhooks import Webhooks


def delete_dweet(dweet, deleted_by):
    """ Delete the dweet (dweets are only marked as deleted) for the user deleted_by """
    with transaction.atomic():
        if deleted_by != dweet.author:
            _record(ModeratorAction.DELETED_DWEET, deleted_by, dweet.author,
                    dweet_id=dweet.id, snapshot=dweet.code)
        dweet.delete()


def delete_comment(comment, deleted_by):
    """ Delete the comment (comments are removed for good) for the user deleted_by """
    with transaction.atomic():
        if deleted_by != comment.author:
            _record(ModeratorAction.DELETED_COMMENT, deleted_by, comment.author,
                    dweet_id=comment.reply_to_id, comment_id=comment.id,
                    snapshot=comment.text)
        comment.delete()


def _record(action, moderator, owner, snapshot, **target):
    entry = ModeratorAction.objects.create(
        action=action,
        moderator_id=moderator.id,
        moderator_username=moderator.username,
        owner_id=owner.id if owner else None,
        owner_username=owner.username if owner else '',
        snapshot=snapshot[:ModeratorAction.SNAPSHOT_LENGTH],
        **target)
    transaction.on_commit(lambda: _tell_mod_chat(entry))


def _tell_mod_chat(entry):
    """
    Post a line about the action to the moderator chat on Discord.

    Only after the action is committed, and from a thread of its own, so that a slow
    or unreachable Discord neither delays nor fails the request. The webhook call
    fails silently; the ModeratorAction is the record, this is only a heads-up.
    """
    def link(prefix, name):
        return '[%s/%s](https://www.dwitter.net/%s/%s)' % (prefix, name, prefix, name)

    what = link('d', entry.dweet_id)
    if entry.action == ModeratorAction.DELETED_COMMENT:
        what = 'a comment (id %s) on %s' % (entry.comment_id, what)
    by = ' by ' + link('u', entry.owner_username) if entry.owner_username else ''
    message = '%s deleted %s%s' % (link('u', entry.moderator_username), what, by)
    Thread(target=Webhooks.send_mod_chat_message, args=(message,), daemon=True).start()
