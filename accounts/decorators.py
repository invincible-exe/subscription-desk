"""Role-based access control decorators.

Which screens a role may open is read from the Role row, so widening what a
role can reach is a database change rather than a code change.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied


def role_required(check):
    """Allow the request only when ``check(user)`` is true.

    Superusers always pass, whatever their role row says. The check itself
    comes from capability flags on Role - no role *name* is hard-coded here.
    """

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            user = request.user
            if user.is_superuser or check(user):
                return view_func(request, *args, **kwargs)
            raise PermissionDenied("You do not have access to this page.")

        return _wrapped

    return decorator


admin_required = role_required(lambda user: user.is_admin_role)
staff_required = role_required(lambda user: user.is_admin_role or user.is_staff_role)
any_role_required = role_required(lambda user: user.role_id is not None)
