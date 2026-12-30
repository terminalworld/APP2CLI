from __future__ import annotations


CAPABILITY_REGISTRY = {
    "project.set_video_profile": {
        "tier": "A",
        "surface": "official_mlt_melt_cli",
        "typed_arguments": {"profile_name": "official_mlt_profile_leaf"},
        "fixed_argv_shape": ["melt", "-profile", "<profile_name>", "color:black", "out=0", "-consumer", "xml:<output_path>"],
        "raw_command_passthrough": False,
        "raw_xml_edit": False,
        "private_shotcut_handler": False,
        "native_plugin": False,
    }
}
