import os

from hypothesis import HealthCheck, settings

# default: quick enough for every run; HYPOTHESIS_PROFILE=thorough for a deep check
settings.register_profile(
    "default", max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile(
    "thorough", max_examples=20000, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
