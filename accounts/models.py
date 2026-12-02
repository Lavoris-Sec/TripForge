from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Keep Django authentication and allow TripForge to extend the account model."""
