from __future__ import annotations

import os
from pathlib import Path


IDENTITY = {
    "gimp_version": "3.2.4",
    "gimp_tag": "GIMP_3_2_4",
    "gimp_commit": "6987b3853c10517eb581deeb20572fb5f99a7086",
    "gegl_version": "0.4.66",
    "gegl_tag": "GEGL_0_4_66",
    "gegl_commit": "3ed6237faa44bc64bdff8dcb2750c734ac680d40",
    "babl_version": "0.1.118",
    "babl_tag": "BABL_0_1_118",
    "babl_commit": "b47df7d3da1fdd3bf751a369a7ce453a63b2bebf",
}


def runtime_environment(*, install_root: str | Path, deps_root: str | Path, profile_root: str | Path) -> dict[str, str]:
    install = Path(install_root).resolve()
    deps = Path(deps_root).resolve()
    profile = Path(profile_root).resolve()
    home = profile / "home"
    config = profile / "xdg-config"
    cache = profile / "xdg-cache"
    data = profile / "xdg-data"
    runtime = profile / "xdg-runtime"
    temp = profile / "tmp"
    for path in (home, config, cache, data, runtime, temp):
        path.mkdir(parents=True, exist_ok=True)
    runtime.chmod(0o700)
    lib_dirs = [
        install / "lib/aarch64-linux-gnu",
        install / "lib",
        deps / "lib/aarch64-linux-gnu",
        deps / "lib",
    ]
    environment = dict(os.environ)
    environment.update(
        {
            "PATH": str(install / "bin") + ":" + environment.get("PATH", ""),
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_CACHE_HOME": str(cache),
            "XDG_DATA_HOME": str(data),
            "XDG_RUNTIME_DIR": str(runtime),
            "TMPDIR": str(temp),
            "TMP": str(temp),
            "TEMP": str(temp),
            "GIMP3_DIRECTORY": str(config / "GIMP/3.0"),
            "GIMP3_CACHEDIR": str(cache / "GIMP/3.0"),
            "GIMP3_TEMPDIR": str(temp / "GIMP"),
            "GTK_A11Y": "1",
            "NO_AT_BRIDGE": "0",
            "GDK_BACKEND": "x11",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "GIO_USE_NETWORK_MONITOR": "base",
            "LD_LIBRARY_PATH": ":".join(str(path) for path in lib_dirs if path.is_dir())
            + ((":" + environment["LD_LIBRARY_PATH"]) if environment.get("LD_LIBRARY_PATH") else ""),
            "GI_TYPELIB_PATH": ":".join(
                str(path)
                for path in (
                    install / "lib/aarch64-linux-gnu/girepository-1.0",
                    install / "lib/girepository-1.0",
                    deps / "lib/aarch64-linux-gnu/girepository-1.0",
                    deps / "lib/girepository-1.0",
                )
                if path.is_dir()
            ),
            "BABL_PATH": str(deps / "lib/aarch64-linux-gnu/babl-0.1"),
            "GEGL_PATH": str(deps / "lib/aarch64-linux-gnu/gegl-0.4"),
        }
    )
    return environment
