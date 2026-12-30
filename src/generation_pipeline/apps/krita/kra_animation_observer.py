from __future__ import annotations
import xml.etree.ElementTree as ET
from zipfile import ZipFile
from generation_pipeline.apps.krita.png_observer import observe_bytes
def observe(path):
    with ZipFile(path) as archive:
        root=ET.fromstring(archive.read('maindoc.xml')); image=next(node for node in root.iter() if node.tag.endswith('IMAGE')); layers=next(node for node in image if node.tag.endswith('layers')); animation=next(node for node in image if node.tag.endswith('animation'))
        layer_records=[{"name":node.attrib.get('name'),"type":node.attrib.get('nodetype'),"animated":bool(node.attrib.get('keyframes')),"visible":node.attrib.get('visible'),"opacity":node.attrib.get('opacity')} for node in layers]
        animation_values={}
        for node in animation:
            name=node.tag.rsplit('}',1)[-1]
            animation_values[name]=dict(sorted(node.attrib.items()))
        projection=observe_bytes(archive.read('mergedimage.png'))
    return {"document":{"width":int(image.attrib['width']),"height":int(image.attrib['height']),"color_space":image.attrib.get('colorspacename')},"layers":layer_records,"animation":animation_values,"projection":projection}
