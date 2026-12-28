from .models import Atelier, AtelierMember, SupportThread


def support_badge_context(request):
    """Provide unread support reply count for authenticated atelier panel pages only."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {"support_unread_count": 0}
    path = getattr(request, "path", "") or ""
    if not path.startswith("/dashboard"):
        return {"support_unread_count": 0}

    atelier_ids = list(
        Atelier.objects.filter(owner=request.user).values_list("id", flat=True)
    )
    if not atelier_ids:
        atelier_ids = list(
            AtelierMember.objects.filter(user=request.user, is_active=True).values_list(
                "atelier_id", flat=True
            )
        )
    if not atelier_ids:
        return {"support_unread_count": 0}

    unread = SupportThread.objects.filter(
        atelier_id__in=atelier_ids,
        source=SupportThread.Source.PANEL,
        is_read_by_user=False,
    ).count()
    return {"support_unread_count": unread}
