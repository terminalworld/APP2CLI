from __future__ import annotations


CAPABILITY_REGISTRY = {
    "image.transform.orthogonal": {
        "tier": "A",
        "surface": "official_gimp_python_gi_libgimp_pdb",
        "fixed_api_methods": {"flip", "rotate"},
        "raw_procedure_passthrough": False,
        "raw_python_passthrough": False,
        "raw_xcf_edit": False,
        "private_handler": False,
    }
}
