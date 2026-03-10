from importlib import import_module

__all__ = ["Browser", "Config", "Video", "cookies", "eprint", "tiktok"]


def __getattr__(name):
    if name == "Browser":
        return import_module(".Browser", __name__).Browser
    if name == "Config":
        return import_module(".Config", __name__).Config
    if name == "Video":
        return import_module(".Video", __name__).Video
    if name == "cookies":
        return import_module(".cookies", __name__)
    if name == "eprint":
        return import_module(".basics", __name__).eprint
    if name == "tiktok":
        return import_module(".tiktok", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
