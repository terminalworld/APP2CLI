import os

import gi
gi.require_version("Gimp", "3.0")
from gi.repository import Gio, Gimp

source = Gio.File.new_for_path(os.environ["GIMP_OBSERVER_INPUT_XCF"])
output = Gio.File.new_for_path(os.environ["GIMP_OBSERVER_OUTPUT_PPM"])
image = Gimp.file_load(Gimp.RunMode.NONINTERACTIVE, source)
if image is None:
    raise RuntimeError("GIMP observer failed to load XCF")
width = image.get_width()
height = image.get_height()
layers = image.get_layers()
if not Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, image, output, None):
    raise RuntimeError("GIMP observer failed to export PPM")
image.delete()
print(f"GIMP_OBSERVER_STATUS ok width={width} height={height} layers={len(layers)}")
