from __future__ import annotations
from typing import Any
from generation_pipeline.apps.godot.window_orchestration import natural_cluster_signature

FORBIDDEN={"expected","gui_post_state","cli_result","verifier","certificate","target_outcome"}
def _keys(value:Any)->set[str]:
    out=set()
    if isinstance(value,dict):
        for key,child in value.items(): out.add(str(key)); out|=_keys(child)
    elif isinstance(value,list):
        for child in value: out|=_keys(child)
    return out

def compile_recipe_request(packet:dict[str,Any],registry:dict[str,Any])->dict[str,Any]:
    if FORBIDDEN&_keys(packet): raise ValueError("recipe compiler received forbidden outcome inputs")
    canonical=packet["canonical_action"]; signature=natural_cluster_signature(canonical)
    candidates=[]
    for entry in registry.get("entries",[]):
        exact=entry.get("cluster_family")==signature["cluster_family"]
        source_compatible=any(
            old.get("trigger_kind")==signature["trigger_kind"]
            and old.get("mutation_verb")==signature["mutation_verb"]
            and bool(set(old.get("handlers",[]))&set(signature["handlers"]))
            and bool(set(old.get("components",[]))&set(signature["components"]))
            for old in entry.get("source_signatures",[])
        )
        if exact or source_compatible:
            candidates.append({"registry_key":entry["registry_key"],"match_basis":"cluster_family" if exact else "source_signature","gui_primitive":entry["gui_primitive"],"capability_id":entry["capability_id"],"argument_schema":entry["argument_schema"]})
    return {"schema_version":"godot_cluster_recipe_request_v1","action_id":packet["action_id"],"cluster_family":signature["cluster_family"],"typed_source_inputs":canonical.get("inputs",[]),"public_labels":canonical.get("public_labels",[]),"seed_recipe":{"component_family":signature["components"],"typed_inputs_required":True},"gui_recipe_candidates":candidates,"observer_recipe":{"artifact_class":canonical.get("observer_class"),"projection_required":True},"target_binding_status":"closed_until_formal","requires_model_completion":not bool(candidates),"target_lane_opened":False,"forbidden_input_count":0}
