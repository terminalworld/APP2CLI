from __future__ import annotations
import json
from typing import Any

FORBIDDEN_FIELDS={"expected","gui_post_state","gui_result","cli_result","verifier_payload","target_outcome"}
def _walk_keys(value:Any)->set[str]:
    out=set()
    if isinstance(value,dict):
        for key,child in value.items(): out.add(str(key)); out|=_walk_keys(child)
    elif isinstance(value,list):
        for child in value: out|=_walk_keys(child)
    return out

def argument_schema(arguments:dict[str,Any])->dict[str,str]:
    def kind(value:Any)->str:
        if isinstance(value,bool): return "bool"
        if isinstance(value,int): return "int"
        if isinstance(value,float): return "float"
        if isinstance(value,str): return "str"
        if isinstance(value,list): return "list"
        if isinstance(value,dict): return "dict"
        return type(value).__name__
    return {name:kind(value) for name,value in sorted(arguments.items())}

def registry_key(*,cluster_family:str,capability_id:str,arguments:dict[str,Any])->str:
    return json.dumps({"cluster_family":cluster_family,"capability_id":capability_id,"arguments":argument_schema(arguments)},sort_keys=True,separators=(",",":"))

def validate_registry(registry:dict[str,Any])->dict[str,Any]:
    if registry.get("schema_version")!="godot_validated_primitive_registry_v1": raise ValueError("unsupported primitive registry")
    if FORBIDDEN_FIELDS&_walk_keys(registry): raise ValueError("primitive registry contains forbidden outcome fields")
    keys=[]
    for entry in registry.get("entries",[]):
        if entry.get("validation_status")!="verified" or not entry.get("evidence_paths"): raise ValueError("registry entry lacks verified evidence")
        if entry.get("target_lane_opened_from_source") is not False: raise ValueError("registry entry violates lane isolation")
        keys.append(entry["registry_key"])
    if len(keys)!=len(set(keys)): raise ValueError("duplicate active primitive signature")
    return registry

def lookup_compatible(registry:dict[str,Any],*,cluster_family:str,capability_id:str,arguments:dict[str,Any])->dict[str,Any]|None:
    validate_registry(registry); key=registry_key(cluster_family=cluster_family,capability_id=capability_id,arguments=arguments)
    return next((entry for entry in registry["entries"] if entry["registry_key"]==key),None)
