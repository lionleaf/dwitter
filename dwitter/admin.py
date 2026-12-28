from django.contrib import admin
from django.utils.text import Truncator
from .models import Comment
from .models import Dweet
from .models import ModeratorAction
from .models import Theme


class DweetAdmin(admin.ModelAdmin):
    raw_id_fields = ('author', 'reply_to', 'likes',)


class CommentAdmin(admin.ModelAdmin):
    raw_id_fields = ('author', 'reply_to',)


admin.site.register(Dweet, DweetAdmin)
admin.site.register(Comment, CommentAdmin)


@admin.register(Theme)
class ThemeAdmin(admin.ModelAdmin):
    list_display = ('month_name', 'title', 'hashtag', 'announced')
    ordering = ('month',)
    readonly_fields = ('announced',)

    @admin.display(description='Month', ordering='month')
    def month_name(self, theme):
        return theme.month.strftime('%Y-%m')


@admin.register(ModeratorAction)
class ModeratorActionAdmin(admin.ModelAdmin):
    """
    The log of what moderators did outside the admin. It can only be read, by
    every moderator. What is done inside the admin is in the admin's own history.
    """
    list_display = ('time', 'moderator_username', 'action', 'target', 'owner_username',
                    'short_snapshot')
    list_filter = ('action', 'moderator_username')
    search_fields = ('=dweet_id', '=comment_id', 'owner_username', 'moderator_username')
    date_hierarchy = 'time'

    @admin.display(description='Target')
    def target(self, entry):
        if entry.comment_id is not None:
            return 'c/%s on d/%s' % (entry.comment_id, entry.dweet_id)
        return 'd/%s' % entry.dweet_id

    @admin.display(description='Snapshot')
    def short_snapshot(self, entry):
        return Truncator(entry.snapshot).chars(80)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_staff

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_staff

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
