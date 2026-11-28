from .models import Member


def family_context(request):
    member = None
    if request.user.is_authenticated:
        member = Member.objects.filter(user=request.user).select_related("family").first()
    return {"current_member": member}
