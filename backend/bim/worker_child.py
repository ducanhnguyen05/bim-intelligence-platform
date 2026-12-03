"""Entry point of the worker's child process.

Kept free of module-level Django imports: a spawned interpreter imports this module to find the target
before Django is set up.
"""


def main(version_id: str, overrides: dict, target_path: str) -> None:
    import importlib

    import django
    from django.conf import settings

    django.setup()
    settings.DATABASES["default"]["NAME"] = overrides["db_name"]
    settings.STORAGE_ROOT = overrides["storage_root"]
    module, _, func = target_path.rpartition(".")
    getattr(importlib.import_module(module), func)(version_id)
