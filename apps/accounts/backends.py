"""
Sign-in that knows about the two gyms (apps.core.sides): an account signs in on its own gym's website or
app, except the owner, who owns both and signs in from either.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from apps.core.sides import all_sides


class SideAwareModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is not None:
            return user
        User = get_user_model()
        username = username if username is not None else kwargs.get(User.USERNAME_FIELD)
        if not username or password is None:
            return None
        owner = User._base_manager.filter(email__iexact=username, role='owner').first()
        if owner and owner.check_password(password) and self.user_can_authenticate(owner):
            return owner
        return None

    def get_user(self, user_id):
        with all_sides():
            return super().get_user(user_id)
