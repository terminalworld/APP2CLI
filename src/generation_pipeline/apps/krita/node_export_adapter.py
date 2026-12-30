from __future__ import annotations
import json
from pathlib import Path
FORBIDDEN={"expected","gui_post_state","source_assertions","verifier","mutation","certificate"}
def reject(value):
    if isinstance(value,dict):
        for key,child in value.items():
            if str(key).casefold() in FORBIDDEN: raise ValueError(f"forbidden Target field: {key}")
            reject(child)
    elif isinstance(value,list):
        for child in value: reject(child)
def find_node(document,path):
    candidates=list(document.topLevelNodes()); current=None
    for name in path:
        matches=[node for node in candidates if node.name()==name]
        if len(matches)!=1: raise ValueError("node path is not unique")
        current=matches[0]; candidates=list(current.childNodes())
    return current
def execute(request):
    reject(request)
    if set(request)!={"schema_version","operation","input_document","output_artifact","arguments"}: raise ValueError("invalid request")
    if request["schema_version"]!="krita_node_export_request_v1" or request["operation"]!="node.export_image": raise ValueError("unsupported request")
    source=Path(request["input_document"]); output=Path(request["output_artifact"]); path=request["arguments"].get("node_path")
    if not source.is_file() or source.suffix.lower()!=".kra": raise ValueError("invalid input document")
    if output.exists() or output.suffix.lower()!=".png" or not output.parent.is_dir(): raise ValueError("output must be fresh PNG")
    if set(request["arguments"])!={"node_path","export_extent"} or request["arguments"]["export_extent"]!="full_document": raise ValueError("invalid export extent")
    if not isinstance(path,list) or not path or any(not isinstance(item,str) or not item for item in path): raise ValueError("invalid node path")
    from krita import InfoObject,Krita
    from PyQt5.QtCore import QRect
    application=Krita.instance(); previous_batchmode=application.batchmode(); application.setBatchmode(True)
    print(json.dumps({"phase":"open"}),flush=True)
    document=application.openDocument(str(source)); document.waitForDone()
    try:
        node=find_node(document,path); print(json.dumps({"phase":"node_save"}),flush=True)
        node.save(str(output),document.xRes(),document.yRes(),InfoObject(),QRect(0,0,document.width(),document.height()))
        print(json.dumps({"phase":"node_save_returned"}),flush=True)
        if not output.is_file() or output.stat().st_size==0: raise RuntimeError("Node.save produced no artifact")
    finally:
        document.close(); application.setBatchmode(previous_batchmode)
    return {"schema_version":"krita_node_export_result_v1","operation":request["operation"],"node_path":path,"output_artifact":str(output),"passed":True,"gui_expected_inputs_used":0,"case_specific_rules":0}
def __main__(arguments):
    if len(arguments)!=2: raise ValueError("expected REQUEST RESULT")
    request=json.loads(Path(arguments[0]).read_text()); result=execute(request); Path(arguments[1]).write_text(json.dumps(result,indent=2,sort_keys=True)+"\n"); print(json.dumps(result,sort_keys=True))
