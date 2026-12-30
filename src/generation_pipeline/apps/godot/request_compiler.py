from __future__ import annotations
import copy
from typing import Any
from generation_pipeline.apps.godot.connector import validate_godot_request
class GodotRequestCompilerError(ValueError): pass
FORBIDDEN_KEYS={"expected","expected_command","gui_post_state","gui_result","source_assertions","verifier","verifier_payload","cli_result","target_outcome","equivalence","mutation_result"}
def walk_keys(value:Any)->set[str]:
 out=set()
 if isinstance(value,dict):
  for key,child in value.items(): out.add(str(key)); out.update(walk_keys(child))
 elif isinstance(value,list):
  for child in value: out.update(walk_keys(child))
 return out
def compile_request(binding:dict[str,Any])->dict[str,Any]:
 if set(binding)!={"capability_id","arguments","fixture_setup"}: raise GodotRequestCompilerError("binding contract is not exact")
 forbidden=FORBIDDEN_KEYS&walk_keys(binding)
 if forbidden: raise GodotRequestCompilerError(f"binding contains forbidden command inputs: {sorted(forbidden)}")
 request={"schema_version":"godot_semantic_request_v1","capability_id":binding["capability_id"],"arguments":copy.deepcopy(binding["arguments"]),"fixture_setup":copy.deepcopy(binding["fixture_setup"])}
 validate_godot_request(request); return request
