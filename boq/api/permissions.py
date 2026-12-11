from rest_framework.permissions import SAFE_METHODS, BasePermission


class CanManageBoQ(BasePermission):
    """Allow read access to tenant members and edits to QS/owner roles."""

    message = "Only organization owners and quantity surveyors can change BoQs."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        return getattr(request.user, "role", None) in {"owner", "qs"}
