from django.contrib import admin
from .models import Comment
from .models import Dweet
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
